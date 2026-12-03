"""Caras: cuenta personas por la cámara y reconoce a quienes Héctor conoce.

Usa dos modelos ONNX pequeños de OpenCV (sin GPU, sin dlib, sin internet al usarlos):
  - YuNet: encuentra las caras de la foto.
  - SFace: convierte cada cara en 128 números (una "huella"). Dos fotos de la misma persona dan huellas parecidas.

Qué se guarda: SOLO la huella numérica de cada persona registrada (~/jarvis_memoria/caras/base.json, permisos 600).
No se guarda ninguna foto de la cara. Registra únicamente a quien lo sepa y esté de acuerdo.

Frases de voz (solo Alonso):
  "¿qué estás viendo?" / "¿cuántas personas hay?" / "¿quién está en la cámara?"   -> cuenta y dice a quién reconoce
  "registra mi cara" / "registra la cara de Ana"                                  -> guarda a quien esté frente a la cámara
  "olvida la cara de Ana"                                                         -> la borra
  "¿qué caras conoces?"                                                           -> lista de nombres

Terminal (en la carpeta del proyecto):
  python3 caras.py instalar                        descarga los dos modelos (una sola vez)
  python3 caras.py probar foto.jpg                 dice cuántas caras ve y a quién reconoce
  python3 caras.py registrar Ana foto1.jpg foto2.jpg
  python3 caras.py camara                          analiza lo que ve la cámara ahora
  python3 caras.py lista | borrar Ana

LÍMITES: cuenta caras, no cuerpos: quien esté de espaldas o muy lejos no aparece. A distancia (caras de menos de
CARA_MIN píxeles) detecta pero no reconoce. Una foto impresa o en un celular puede engañar al reconocimiento.

Variables de entorno (todas opcionales):
  JARVIS_CARAS_UMBRAL=0.40         parecido mínimo para decir un nombre (más alto = más estricto)
  JARVIS_CARAS_UMBRAL_ALARMA=0.50  parecido mínimo para NO dar la alarma (ver JARVIS_CARAS_ALARMA)
  JARVIS_CARAS_GIRO=90ccw          cómo girar la foto de la cámara (0, 90ccw, 90cw, 180); por defecto igual que camara.py
  JARVIS_CARAS_MIN=48              ancho mínimo (px) de una cara para intentar reconocerla
  JARVIS_CARAS_ALARMA=1            la vigilancia NO da la alarma si ve solo personas conocidas (APAGADO por defecto)
"""
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.request
from pathlib import Path

import perfiles

try:
    import adb_seguro
    _log = adb_seguro.log
except Exception:
    def _log(m):
        print(m, flush=True)

CARPETA = perfiles.RAIZ / "caras"
BASE = CARPETA / "base.json"
MODELOS = CARPETA / "modelos"
YUNET = MODELOS / "face_detection_yunet_2023mar.onnx"
SFACE = MODELOS / "face_recognition_sface_2021dec.onnx"
_ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models/"
DESCARGAS = {
    YUNET: (_ZOO + "face_detection_yunet/face_detection_yunet_2023mar.onnx", 100_000),
    SFACE: (_ZOO + "face_recognition_sface/face_recognition_sface_2021dec.onnx", 10_000_000),
}  # (dirección, tamaño mínimo en bytes: por debajo es un error o un puntero de git-lfs, no el modelo)

UMBRAL = float(os.environ.get("JARVIS_CARAS_UMBRAL", "0.40"))
UMBRAL_ALARMA = float(os.environ.get("JARVIS_CARAS_UMBRAL_ALARMA", "0.50"))
DET_MIN = float(os.environ.get("JARVIS_CARAS_DET", "0.7"))
CARA_MIN = int(os.environ.get("JARVIS_CARAS_MIN", "48"))
LADO_MAX = int(os.environ.get("JARVIS_CARAS_LADO", "1280"))
GIRO_CAMARA = os.environ.get("JARVIS_CARAS_GIRO", "90ccw")  # camara.py gira 90° antihorario antes de detectar personas
MAX_MUESTRAS = 8  # huellas por persona; al pasar de ahí se descarta la más vieja

REGLAS = (
    "CARAS: si Alonso pregunta qué ves, cuántas personas hay o quién está en la cámara, usa quien_hay. "
    "Para guardar la cara de alguien usa registrar_cara(nombre) solo si Alonso lo pidió y esa persona está frente a la cámara. "
    "Para borrarla usa olvidar_cara(nombre). Nunca inventes quién aparece: di solo lo que devuelve la herramienta. "
)

_NUM = ["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce"]
_motor = {"det": None, "rec": None, "cv2": None, "np": None, "error": None}
_lock = threading.Lock()        # el motor no es seguro entre hilos
_base_lock = threading.Lock()


class ErrorCaras(Exception):
    """Algo impide analizar (faltan modelos, cámara sin configurar...). El texto se puede decir en voz alta."""


class ErrorSinImagen(ErrorCaras):
    """La cámara en vivo no mandó ningún fotograma en todo el tiempo de espera."""


# --- Utilidades ------------------------------------------------------------------------------------
def _sin_tildes(t):
    return "".join(c for c in unicodedata.normalize("NFD", t or "") if unicodedata.category(c) != "Mn")


def _clave(nombre):
    return re.sub(r"\s+", " ", _sin_tildes(nombre).lower()).strip()


def _pal(n):
    return _NUM[n] if 0 <= n < len(_NUM) else str(n)


def _lista(nombres):
    vistos = []
    for n in nombres:
        if n not in vistos:
            vistos.append(n)
    if len(vistos) <= 1:
        return "".join(vistos)
    return ", ".join(vistos[:-1]) + " y " + vistos[-1]


# --- Base de huellas -------------------------------------------------------------------------------
def _leer_base():
    try:
        return json.loads(BASE.read_text(encoding="utf-8")).get("personas", {})
    except FileNotFoundError:
        return {}
    except Exception as e:
        _log(f"CARAS base ilegible ({type(e).__name__}); se ignora")
        return {}


def _guardar_base(personas):
    CARPETA.mkdir(parents=True, exist_ok=True)
    CARPETA.chmod(0o700)
    tmp = BASE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "personas": personas}), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(BASE)


def nombres_registrados():
    return [p["nombre"] for p in _leer_base().values()]


def _mejor(emb, personas):
    """(nombre, parecido) de la persona registrada más parecida a esta huella; (None, 0.0) si no hay base."""
    np = _motor["np"]
    mejor, sim = None, -1.0
    for p in personas.values():
        for m in p["muestras"]:
            s = float(np.dot(emb, np.asarray(m, dtype=np.float32)))
            if s > sim:
                mejor, sim = p["nombre"], s
    return (mejor, sim) if mejor else (None, 0.0)


# --- Motor (lo único que usa los modelos) ----------------------------------------------------------
def _modelo_ok(ruta):
    return ruta.is_file() and ruta.stat().st_size >= DESCARGAS[ruta][1]


def _cargar():
    """Carga YuNet y SFace la primera vez. Lanza ErrorCaras con un texto claro si falta algo."""
    if _motor["det"] is not None:
        return
    try:
        import cv2
        import numpy as np
    except Exception:
        raise ErrorCaras("Error: falta OpenCV o numpy en la PC (pip install opencv-python numpy).")
    if not (hasattr(cv2, "FaceDetectorYN") and hasattr(cv2, "FaceRecognizerSF")):
        raise ErrorCaras(f"Error: tu OpenCV ({cv2.__version__}) es muy viejo para reconocer caras; necesita la 4.5.4 o más nueva.")
    faltan = [r.name for r in (YUNET, SFACE) if not _modelo_ok(r)]
    if faltan:
        raise ErrorCaras("Error: faltan los modelos de caras. En la terminal corre: python3 caras.py instalar")
    try:
        _motor["det"] = cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), DET_MIN, 0.3, 50)
        _motor["rec"] = cv2.FaceRecognizerSF.create(str(SFACE), "")
    except Exception as e:
        _motor["det"] = _motor["rec"] = None
        raise ErrorCaras(f"Error: no pude cargar los modelos de caras ({type(e).__name__}). Vuelve a correr: python3 caras.py instalar")
    _motor["cv2"], _motor["np"] = cv2, np


def _preparar(img, giro):
    cv2 = _motor["cv2"]
    r = {"90ccw": cv2.ROTATE_90_COUNTERCLOCKWISE, "90cw": cv2.ROTATE_90_CLOCKWISE, "180": cv2.ROTATE_180}.get(giro)
    if r is not None:
        img = cv2.rotate(img, r)
    h, w = img.shape[:2]
    if max(h, w) > LADO_MAX:
        esc = LADO_MAX / max(h, w)
        img = cv2.resize(img, (int(w * esc), int(h * esc)), interpolation=cv2.INTER_AREA)
    return img


def _detectar(img, giro="", cara_min=None):
    """Devuelve una lista de caras [{caja, score, pequena, emb}] de izquierda a derecha. `emb` es None si es muy pequeña."""
    with _lock:
        _cargar()
        np = _motor["np"]
        img = _preparar(img, giro)
        h, w = img.shape[:2]
        _motor["det"].setInputSize((w, h))
        _, filas = _motor["det"].detect(img)
        salida = []
        for f in (filas if filas is not None else []):
            x, y, ancho, alto = [int(v) for v in f[:4]]
            d = {"caja": (x, y, ancho, alto), "score": float(f[14]), "pequena": ancho < (cara_min or CARA_MIN), "emb": None}
            if not d["pequena"]:
                try:
                    emb = _motor["rec"].feature(_motor["rec"].alignCrop(img, f)).flatten().astype(np.float32)
                    d["emb"] = emb / (np.linalg.norm(emb) or 1.0)
                except Exception as e:
                    _log(f"CARAS huella falló {type(e).__name__}: {str(e)[:100]}")
            salida.append(d)
        salida.sort(key=lambda d: d["caja"][0])
        return salida


def analizar(img, giro="", cara_min=None):
    """Detecta las caras de una imagen BGR y dice a quién conoce: [{caja, score, pequena, nombre, sim}]."""
    caras = _detectar(img, giro, cara_min)
    personas = _leer_base()
    for d in caras:
        d["nombre"], d["sim"] = None, 0.0
        if d["emb"] is not None and personas:
            nombre, sim = _mejor(d["emb"], personas)
            d["sim"] = sim
            if sim >= UMBRAL:
                d["nombre"] = nombre
    return caras


# --- Cámara ----------------------------------------------------------------------------------------
def _leer_foto(ruta):
    _cargar()
    img = _motor["cv2"].imread(str(ruta))
    if img is None:
        raise ErrorCaras("Error: no pude abrir la foto de la cámara.")
    return img


def _tomar_foto():
    import camara
    if not camara.URL:
        raise ErrorCaras("Error: falta configurar JARVIS_CAM_URL con la dirección RTSP de la cámara.")
    if not camara.capturar():
        raise ErrorCaras("Error: no pude conectar con la cámara. Puede estar apagada, sin wifi o ocupada.")
    return camara.FOTO


def foto_y_analizar():
    """Toma una foto de la cámara ahora y devuelve el análisis de sus caras."""
    ruta = _tomar_foto()
    return analizar(_leer_foto(ruta), GIRO_CAMARA)


def solo_conocidos(ruta, giro=None):
    """True si en la foto hay al menos una cara y TODAS son de personas registradas (con parecido alto y tamaño suficiente)."""
    rs = analizar(_leer_foto(ruta), GIRO_CAMARA if giro is None else giro)
    return bool(rs) and all(d["nombre"] and not d["pequena"] and d["sim"] >= UMBRAL_ALARMA for d in rs)


def describir(rs):
    n = len(rs)
    if n == 0:
        return "No veo a nadie frente a la cámara."
    conocidos = [d["nombre"] for d in rs if d["nombre"]]
    k = n - len(conocidos)
    cant = "una persona" if n == 1 else f"{_pal(n)} personas"
    if not conocidos:
        return "Veo una persona y no está en mi base de datos." if n == 1 else f"Veo {cant} y ninguna está en mi base de datos."
    if k == 0:
        return f"Veo una persona: es {conocidos[0]}." if n == 1 else f"Veo {cant}: {_lista(conocidos)}."
    faltan = "una no está" if k == 1 else f"{_pal(k)} no están"
    return f"Veo {cant}. Reconozco a {_lista(conocidos)}, y {faltan} en mi base de datos."


# --- Reconocer a quien toca el timbre (perfil de mamita) --------------------------------------------
# Usa los fotogramas de la cámara en vivo (vivo.py), así no pelea con la cámara por una segunda conexión.
# SOLO dice nombres de quienes Alonso registró antes (registrar_cara es solo de Alonso). Siempre con "creo que":
# una foto o un parecido pueden engañar, así que nunca se presenta como una certeza ni como una llave para abrir.
CARA_MIN_VIVO = int(os.environ.get("JARVIS_CARAS_MIN_VIVO", "36"))   # el fotograma en vivo es de 480 px: las caras salen más chicas
_pedido_log = {"modelos": False}


def disponible():
    """(True, "") si se pueden reconocer caras; si no, (False, motivo). No lanza errores."""
    try:
        _cargar()
        return True, ""
    except ErrorCaras as e:
        return False, str(e)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def preparar_modelos_en_segundo_plano():
    """Al arrancar Héctor: si faltan los dos modelos, los baja solos (una sola vez, ~40 MB). El log dice qué pasó."""
    if _modelo_ok(YUNET) and _modelo_ok(SFACE):
        return

    def _trabajo():
        try:
            _log("CARAS faltan los modelos; los descargo ahora (una sola vez)")
            instalar()
            _log("CARAS modelos instalados")
        except Exception as e:
            _log(f"CARAS no pude descargar los modelos ({type(e).__name__}); corre a mano: python3 caras.py instalar")

    threading.Thread(target=_trabajo, daemon=True, name="caras-modelos").start()


def analizar_jpeg(datos):
    """Analiza un JPEG (bytes) de la cámara en vivo. Mismo giro que la foto normal de la cámara."""
    _cargar()
    np, cv2 = _motor["np"], _motor["cv2"]
    img = cv2.imdecode(np.frombuffer(datos, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ErrorCaras("Error: no pude abrir el fotograma de la cámara.")
    return analizar(img, GIRO_CAMARA, CARA_MIN_VIVO)  # en el fotograma en vivo las caras salen más chicas


def _puntaje(rs):
    return (sum(1 for d in rs if d["nombre"]), sum(1 for d in rs if not d["pequena"]), len(rs))


def identificar_en_vivo(max_seg=12.0, extra_seg=3.0):
    """Mira los fotogramas de la cámara en vivo hasta max_seg segundos y devuelve el mejor análisis (lista de caras).
    Corta antes si todas las caras de un fotograma ya están reconocidas; si solo ve desconocidas, espera extra_seg más
    por si en otro fotograma sale mejor. Lista vacía = no vio ninguna cara. Lanza ErrorCaras si no se puede analizar."""
    import vivo
    _cargar()  # si faltan los modelos, falla YA (y no tras esperar fotogramas para luego decir «no veo a nadie»)
    t0 = time.time()
    visto, mejor, primera, hubo = None, [], None, False
    while time.time() - t0 < max_seg:
        marca = vivo._est.get("t")
        jpg = vivo.fotograma()
        if jpg and marca != visto:
            visto = marca
            hubo = True
            rs = analizar_jpeg(jpg)
            if rs and _puntaje(rs) > _puntaje(mejor):
                mejor = rs
            if rs and primera is None:
                primera = time.time()
            if rs and all(d["nombre"] for d in rs):
                break
            if primera and time.time() - primera > extra_seg:
                break
        time.sleep(0.4)
    if not hubo:
        raise ErrorSinImagen("Error: la cámara en vivo no mandó imagen.")
    return mejor


def frase_puerta(rs, tratamiento=""):
    """Qué decir de quien está en la puerta. tratamiento="mamita" para hablarle a ella (de usted); "" para un aviso neutro.
    Devuelve None si no se vio ninguna cara."""
    if not rs:
        return None
    ella = f", {tratamiento}" if tratamiento else ""
    y = f", {tratamiento}, y" if tratamiento else " y"   # "…en la puerta, mamita, y no la conozco" / "…en la puerta y no la conozco"
    cierre = " Échele un vistazo en la pantalla antes de abrir." if tratamiento else " Échale un vistazo a la cámara antes de abrir."
    conocidos = []
    for d in rs:
        if d["nombre"] and d["nombre"] not in conocidos:
            conocidos.append(d["nombre"])
    n = len(rs)
    desconocidos = n - sum(1 for d in rs if d["nombre"])
    lejos = all(d["pequena"] for d in rs)
    if not conocidos and lejos:
        return f"Veo a alguien en la puerta{ella}, pero está lejos y no lo distingo." + cierre
    if conocidos and not desconocidos:
        quien = _lista(conocidos)
        return (f"Creo que es {quien}{ella}." if len(conocidos) == 1 and n == 1 else f"Creo que son {quien}{ella}.") + cierre
    if conocidos:
        resto = "una persona más que no conozco" if desconocidos == 1 else f"{_pal(desconocidos)} personas más que no conozco"
        return f"Veo a {_pal(n)} personas{ella}. Creo que está {_lista(conocidos)}, y hay {resto}." + cierre
    if n == 1:
        return f"Hay una persona en la puerta{y} no la conozco." + cierre
    return f"Hay {_pal(n)} personas en la puerta{y} no las conozco." + cierre


# --- Registro --------------------------------------------------------------------------------------
def _guardar_muestras(nombre, embs):
    with _base_lock:
        personas = _leer_base()
        k = _clave(nombre)
        p = personas.setdefault(k, {"nombre": nombre.strip(), "muestras": [], "creada": time.time()})
        p["muestras"] = (p["muestras"] + [[round(float(v), 6) for v in e] for e in embs])[-MAX_MUESTRAS:]
        _guardar_base(personas)
        return len(p["muestras"])


def registrar_fotos(nombre, imagenes, probar_giros=True):
    """Registra a `nombre` con fotos (imágenes BGR). Cada foto debe tener UNA sola cara. Devuelve (guardadas, avisos)."""
    embs, avisos = [], []
    for i, img in enumerate(imagenes, 1):
        rs = []
        for giro in (["", "90ccw", "90cw", "180"] if probar_giros else [""]):
            rs = _detectar(img, giro)
            if rs:
                break
        grandes = [d for d in rs if d["emb"] is not None]
        if len(rs) == 0:
            avisos.append(f"foto {i}: no vi ninguna cara")
        elif len(rs) > 1:
            avisos.append(f"foto {i}: hay {len(rs)} caras, usa fotos con una sola persona")
        elif not grandes:
            avisos.append(f"foto {i}: la cara es demasiado pequeña")
        else:
            embs.append(grandes[0]["emb"])
    if embs:
        _guardar_muestras(nombre, embs)
        _log(f"CARAS registrada {nombre!r} con {len(embs)} huella(s)")
    return len(embs), avisos


def registrar_desde_camara(nombre, tomas=3):
    """Toma varias fotos con la cámara y guarda la cara de quien esté solo frente a ella."""
    embs, motivo = [], ""
    for i in range(tomas):
        if i:
            time.sleep(1)
        rs = _detectar(_leer_foto(_tomar_foto()), GIRO_CAMARA)
        grandes = [d for d in rs if d["emb"] is not None]
        if len(rs) == 1 and grandes:
            embs.append(grandes[0]["emb"])
        elif len(rs) > 1:
            motivo = f"veo {_pal(len(rs))} caras; tiene que estar una sola persona frente a la cámara"
        elif rs and not grandes:
            motivo = "la cara se ve muy pequeña; acércate a la cámara"
        else:
            motivo = "no veo ninguna cara; mira hacia la cámara"
    if not embs:
        raise ErrorCaras(f"No pude guardar la cara: {motivo}.")
    n = _guardar_muestras(nombre, embs)
    _log(f"CARAS registrada {nombre!r} desde la cámara ({len(embs)} toma(s), {n} huellas en total)")
    return len(embs)


def olvidar(nombre):
    with _base_lock:
        personas = _leer_base()
        if personas.pop(_clave(nombre), None) is None:
            return False
        _guardar_base(personas)
    _log(f"CARAS olvidada {nombre!r}")
    return True


# --- Herramientas para el modelo -------------------------------------------------------------------
def _admin():
    return perfiles.actual()["admin"]


def quien_hay(pregunta: str = "") -> str:
    """Mira la cámara ahora mismo, cuenta cuántas personas hay y dice a quién reconoce por la cara.

    Args:
        pregunta: Lo que Alonso quiere saber, por ejemplo "¿cuántas personas hay?". Se puede dejar vacío.
    """
    if not _admin():
        return "Error: sin permiso."
    try:
        return describir(foto_y_analizar())
    except ErrorCaras as e:
        return str(e)


def registrar_cara(nombre: str) -> str:
    """Guarda la cara de la persona que está frente a la cámara con ese nombre, para reconocerla después.

    Args:
        nombre: Cómo se llama la persona, por ejemplo "Ana". Úsala solo si Alonso lo pidió y la persona está de acuerdo.
    """
    if not _admin():
        return "Error: sin permiso."
    nombre = (nombre or "").strip()
    if not nombre:
        return "¿De quién es la cara? Dime, por ejemplo: registra la cara de Ana."
    try:
        n = registrar_desde_camara(nombre)
    except ErrorCaras as e:
        return str(e)
    return (f"Listo, guardé la cara de {nombre} ({n} toma{'s' if n > 1 else ''}). Solo guardo una huella numérica en esta "
            f"computadora, no la foto. Para borrarla, dime: olvida la cara de {nombre}.")


def olvidar_cara(nombre: str) -> str:
    """Borra de la base la cara guardada de una persona.

    Args:
        nombre: El nombre con el que se guardó, por ejemplo "Ana".
    """
    if not _admin():
        return "Error: sin permiso."
    return f"Listo, ya no recuerdo la cara de {nombre}." if olvidar(nombre) else f"No tengo ninguna cara guardada de {nombre}."


def caras_registradas() -> str:
    """Dice los nombres de las personas cuya cara tiene guardada."""
    if not _admin():
        return "Error: sin permiso."
    n = nombres_registrados()
    return "Conozco la cara de " + _lista(n) + "." if n else "Todavía no tengo ninguna cara guardada."


HERRAMIENTAS = (quien_hay, registrar_cara, olvidar_cara, caras_registradas)


# --- Órdenes directas por voz (sin pasar por el modelo) --------------------------------------------
_RE_REGISTRAR = re.compile(r"\b(registra|guarda|memoriza|aprende|anota)\w*\b.*\b(cara|rostro)\b")
_RE_OLVIDAR = re.compile(r"\b(olvida|borra|elimina|quita)\w*\b.*\b(cara|rostro)\b")
_RE_LISTA = re.compile(r"\b(que|cuales|quienes)\b.*\b(caras|rostros|personas)\b.*\b(conoces|sabes|tienes|registrad\w+|guardad\w+)\b")
_RE_QUIEN = re.compile(r"\bcuant[ao]s personas\b|\bquienes? (hay|esta|estan)\b|\bque (ves|ve|estas viendo|estas mirando|miras)\b"
                       r"|\bquien (hay|esta) (ahi|en la camara|en la puerta|afuera|en casa)\b")
_RE_OTRA_COSA = re.compile(r"\b(tele|tv|television|pantalla|foto|fotos|imagen|pagina|video|musica|mapa|archivo|codigo)\b")  # "¿qué ves en la tele?" no es de la cámara
_RE_NOMBRE = re.compile(r"\b(?:cara|rostro)\s+(?:de|del|como)\s+([a-záéíóúñü]+)")
_NO_NOMBRE = {"el", "la", "ella", "él", "esta", "este", "esa", "ese", "una", "un", "persona", "alguien", "quien", "que"}


def _nombre_pedido(texto):
    t = texto.lower()
    if re.search(r"\bmi (cara|rostro)\b", t):
        return perfiles.actual()["nombre"]
    m = _RE_NOMBRE.search(t)
    if m and m.group(1) not in _NO_NOMBRE:
        return m.group(1).capitalize()
    return ""


def atajo(texto):
    """Órdenes de caras por voz. Devuelve el texto de respuesta, o None si el mensaje no es de esto."""
    if not _admin():
        return None
    t = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", _sin_tildes(texto).lower())).strip()
    import recibimiento
    visita = recibimiento.visita_actual()  # nombre de la invitada si hay visita en casa, o None
    if _RE_OLVIDAR.search(t):
        if visita:
            return "Eso solo se puede pedir cuando no hay visita en casa."
        nombre = _nombre_pedido(texto)
        return olvidar_cara(nombre) if nombre else "¿La cara de quién? Dime: olvida la cara de Ana."
    if _RE_REGISTRAR.search(t):
        nombre = _nombre_pedido(texto)
        if not nombre:
            return "¿De quién es la cara? Dime, por ejemplo: registra la cara de Ana."
        if visita and _clave(nombre) != _clave(visita):
            return "Con visita en casa solo puedo guardar la cara de la visita, no la de otra persona."
        return registrar_cara(nombre)
    if _RE_LISTA.search(t):
        return caras_registradas()
    if _RE_QUIEN.search(t) and not _RE_OTRA_COSA.search(t):
        import camara
        if not camara.URL:
            return None  # sin cámara configurada, "qué ves" puede ser otra cosa: que siga el flujo normal
        return quien_hay()
    return None


_RE_PUERTA_TIA = re.compile(
    r"\bquien (?:esta|hay|anda|viene|vino|llego|toco|timbro|llamo|toca|llama|esta tocando|esta llamando)\b.{0,25}"
    r"\b(?:puerta|entrada|porton|afuera|timbre|camara|reja|casa)\b"
    r"|\bquien (?:esta|anda) (?:tocando|llamando|afuera)\b"
    r"|\bquien (?:toco|timbro|llamo|llego|vino)\b"
    r"|\bquien es (?:el|la|esa|ese) (?:de la puerta|que (?:toco|llego|esta))\b"
    r"|\b(?:reconoces?|conoces?) (?:a )?(?:quien|la persona|el que)\b.{0,25}\b(?:puerta|camara|timbre|afuera)\b")


def atajo_tia(texto):
    """«Héctor, ¿quién está en la puerta?» dicho por mamita: abre la cámara en vivo (~60 s, como «muéstrame la cámara»),
    mira la cara y dice a quién cree reconocer (solo a quienes Alonso registró). Sin pasar por el modelo.
    None si el mensaje no es de eso."""
    t = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", _sin_tildes(texto).lower())).strip()
    if len(t) > 90 or not _RE_PUERTA_TIA.search(t):
        return None
    import camara
    import vivo
    if not camara.URL:
        return None
    if not vivo.abrir_por_voz(60):
        return "No pude abrir la cámara, mamita. Alonso la puede ayudar."
    try:
        frase = frase_puerta(identificar_en_vivo(max_seg=9.0, extra_seg=2.0), "mamita")
    except ErrorSinImagen:
        _log("CARAS mamita pidió ver quién está en la puerta, pero la cámara no mandó imagen")
        return "La cámara no me responde, mamita. Alonso la puede ayudar."
    except ErrorCaras as e:
        if not _pedido_log["modelos"]:  # el motivo técnico va al log, no a su voz
            _pedido_log["modelos"] = True
            _log(f"CARAS mamita pidió reconocer a quien está en la puerta, pero no se pudo: {e}")
        return "Aquí está la cámara, mamita. Todavía no sé reconocer caras, mírelo usted en la pantalla."
    except Exception as e:
        _log(f"CARAS error reconociendo para mamita {type(e).__name__}: {e}")
        return "Aquí está la cámara, mamita. No logré distinguir quién es, mírelo usted en la pantalla."
    return frase or "Aquí está la cámara, mamita. No veo a nadie frente a la puerta ahora mismo."


# --- Terminal --------------------------------------------------------------------------------------
def instalar():
    MODELOS.mkdir(parents=True, exist_ok=True)
    for ruta, (url, minimo) in DESCARGAS.items():
        if _modelo_ok(ruta):
            print(f"Ya está: {ruta.name}")
            continue
        print(f"Descargando {ruta.name} ...")
        tmp = ruta.with_suffix(".tmp")
        urllib.request.urlretrieve(url, tmp)
        if tmp.stat().st_size < minimo:
            tmp.unlink()
            sys.exit(f"La descarga de {ruta.name} salió demasiado pequeña (no es el modelo). Revisa tu internet y repite.")
        tmp.replace(ruta)
        print(f"  listo ({ruta.stat().st_size // 1024} KB) -> {ruta}")
    print("Modelos instalados.")


def _imagen(ruta):
    _cargar()
    img = _motor["cv2"].imread(ruta)
    if img is None:
        sys.exit(f"No pude abrir la imagen: {ruta}")
    return img


def _main(argv):
    if not argv:
        print(__doc__)
        return
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "instalar":
            instalar()
        elif cmd == "lista":
            n = nombres_registrados()
            print("Caras guardadas: " + ", ".join(n) if n else "No hay caras guardadas.")
        elif cmd == "borrar" and args:
            print("Borrada." if olvidar(" ".join(args)) else "No existe.")
        elif cmd == "probar" and args:
            t0 = time.time()
            rs = analizar(_imagen(args[0]), args[1] if len(args) > 1 else "")
            for i, d in enumerate(rs, 1):
                print(f"  cara {i}: ancho={d['caja'][2]}px detección={d['score']:.2f} "
                      f"{'reconocida: ' + d['nombre'] if d['nombre'] else 'desconocida'} (parecido {d['sim']:.2f})"
                      f"{' [muy pequeña, no se reconoce]' if d['pequena'] else ''}")
            print(describir(rs), f"({(time.time() - t0) * 1000:.0f} ms)")
        elif cmd == "registrar" and len(args) >= 2:
            n, avisos = registrar_fotos(args[0], [_imagen(a) for a in args[1:]])
            for a in avisos:
                print("  aviso:", a)
            print(f"{args[0]}: {n} huella(s) guardada(s).")
        elif cmd == "camara":
            print(describir(foto_y_analizar()))
        else:
            print(__doc__)
    except ErrorCaras as e:
        sys.exit(str(e))


if __name__ == "__main__":
    _main(sys.argv[1:])
