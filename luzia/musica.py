"""Música de Héctor: gustos por persona y reproducción automática en YouTube en la TV Stick.

- guardar_gusto_musical("Miriam", gusta="salsa clásica") -> queda en ~/jarvis_memoria/<perfil>/musica.json
- "Héctor, pon la música de Miriam" -> busca en YouTube algo que le guste (nunca lo que no le gusta),
  lo abre en la app de YouTube de la TV Stick como MIX, así sigue sonando sola.
- musica_control: pausa, seguir, siguiente, anterior, parar, volumen.

Sin cuenta ni API de YouTube: se busca en la web de YouTube y, si falla, con DuckDuckGo (ddgs).
Variables opcionales: JARVIS_YT_PAQUETE (app de YouTube de la stick; por defecto la de Android TV).
"""
import json
import os
import random
import re
import shlex
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

import perfiles
import tvstick

PAQUETE_YT = os.environ.get("JARVIS_YT_PAQUETE", "com.google.android.youtube.tv")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
      "Accept-Language": "es-419,es;q=0.9"}
ACTIVA = {}  # perfil -> (dispositivo, momento): dónde empezó a sonar música, para "pausa" / "siguiente"
_lock = threading.Lock()
VIGENCIA_CONTROL = 3 * 3600

REGLAS = (
    "MÚSICA: si el usuario te cuenta qué música le gusta o no le gusta a alguien, guárdalo con "
    "guardar_gusto_musical (no con recordar). Para poner música usa poner_musica (quien=nombre si pide "
    "'la música de X' y X es una persona; si pide un artista, canción o género usa busqueda=eso, por ejemplo "
    "busqueda='Soda Stereo'); se abre sola en YouTube en la TV. Si pide música sin decir cuál, pregúntale cuál. No digas que sonó "
    "hasta que la herramienta lo confirme. Para pausa, siguiente o volumen usa musica_control. "
)


def _sin(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn").strip()


def _archivo():
    return perfiles.carpeta() / "musica.json"


def _cargar():
    try:
        d = json.loads(_archivo().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _guardar(d):
    tmp = _archivo().with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_archivo())


def _items(texto):
    return [x.strip() for x in re.split(r"[;\n]|,(?!\d)", texto or "") if x.strip()]


def bloque(texto=""):
    """Gustos guardados, para el prompt del modelo."""
    d = _cargar()
    if not d:
        return ""
    lin = []
    for v in d.values():
        if not isinstance(v, dict):
            continue
        partes = []
        if v.get("gusta"):
            partes.append("le gusta: " + ", ".join(v["gusta"]))
        if v.get("no_gusta"):
            partes.append("NO le gusta: " + ", ".join(v["no_gusta"]))
        if partes:
            lin.append(f"- {v['nombre']}: " + "; ".join(partes))
    return ("\n\nGustos musicales guardados:\n" + "\n".join(lin)) if lin else ""


def guardar_gusto_musical(persona: str, gusta: str = "", no_gusta: str = "") -> str:
    """Guarda la música que le gusta o no le gusta a una persona, para ponérsela después.

    Args:
        persona: Nombre de la persona, por ejemplo "Miriam".
        gusta: Música, artistas o géneros que le gustan, separados por comas. Vacío si no aplica.
        no_gusta: Música, artistas o géneros que NO le gustan, separados por comas. Vacío si no aplica.
    """
    clave = _sin(persona)
    if not clave:
        return "Error: falta el nombre de la persona."
    g, n = _items(gusta), _items(no_gusta)
    if not g and not n:
        return "Error: dime qué le gusta o qué no le gusta."
    with _lock:
        d = _cargar()
        v = d.setdefault(clave, {"nombre": persona.strip().title(), "gusta": [], "no_gusta": [], "reciente": []})
        for x in g:
            if _sin(x) not in map(_sin, v["gusta"]):
                v["gusta"].append(x)
            v["no_gusta"] = [y for y in v["no_gusta"] if _sin(y) != _sin(x)]  # si ahora le gusta, ya no es rechazo
        for x in n:
            if _sin(x) not in map(_sin, v["no_gusta"]):
                v["no_gusta"].append(x)
            v["gusta"] = [y for y in v["gusta"] if _sin(y) != _sin(x)]
        _guardar(d)
    return f"Guardado para {v['nombre']}."


def olvidar_gusto_musical(persona: str, texto: str = "") -> str:
    """Borra un gusto musical guardado (o todos los de la persona si no se indica texto).

    Args:
        persona: Nombre de la persona.
        texto: Parte del gusto a borrar. Vacío para borrar todo lo de esa persona.
    """
    clave = _sin(persona)
    with _lock:
        d = _cargar()
        if clave not in d:
            return "No tengo nada guardado de esa persona."
        if not texto.strip():
            d.pop(clave)
            _guardar(d)
            return "Listo, olvidé sus gustos musicales."
        t, v = _sin(texto), d[clave]
        antes = len(v["gusta"]) + len(v["no_gusta"])
        v["gusta"] = [x for x in v["gusta"] if t not in _sin(x)]
        v["no_gusta"] = [x for x in v["no_gusta"] if t not in _sin(x)]
        _guardar(d)
        return f"Olvidados: {antes - len(v['gusta']) - len(v['no_gusta'])}"


# --- YouTube ---------------------------------------------------------------------------------

def _web_youtube(q):
    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q) + "&sp=EgIQAQ%3D%3D"
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as r:
        html = r.read().decode("utf-8", "replace")
    out = []
    for m in re.finditer(r'"videoRenderer":\{"videoId":"([\w-]{11})".{0,1500}?"title":\{"runs":\[\{"text":"(.*?)"\}', html, re.S):
        out.append((m.group(1), json.loads('"' + m.group(2) + '"') if "\\" in m.group(2) else m.group(2)))
    return out


def _ddg_youtube(q):
    from ddgs import DDGS
    out = []
    for r in DDGS().videos(q + " youtube", max_results=10):
        m = re.search(r"(?:v=|youtu\.be/)([\w-]{11})", r.get("content", ""))
        if m:
            out.append((m.group(1), r.get("title", "")))
    return out


def buscar_youtube(q):
    """Lista de (id, título). Prueba la web de YouTube y, si no hay nada, DuckDuckGo."""
    for f in (_web_youtube, _ddg_youtube):
        try:
            r = f(q)
            if r:
                return list(dict.fromkeys(r))
        except Exception as e:
            tvstick._log(f"MUSICA buscar {f.__name__} error {type(e).__name__}: {e}")
    return []


def _adb_shell(disp, comando, timeout=10):
    r = subprocess.run([shutil.which("adb"), "-s", disp, "shell", comando],
                       capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()


def _abrir_video(vid, disp, mix=True):
    """Abre el video en la app de YouTube de la stick. Con mix=True sigue con videos parecidos sola."""
    if not re.fullmatch(r"[\w-]{11}", vid) or not shutil.which("adb"):
        return False
    url = f"https://www.youtube.com/watch?v={vid}" + (f"&list=RD{vid}" if mix else "")
    if not tvstick._tecla("KEYCODE_WAKEUP", disp):
        return False
    for pkg in (PAQUETE_YT, ""):
        cmd = "am start -a android.intent.action.VIEW -d " + shlex.quote(url) + (f" -p {shlex.quote(pkg)}" if pkg else "")
        try:
            rc, out = _adb_shell(disp, cmd)
        except Exception as e:
            tvstick._log(f"MUSICA abrir error {type(e).__name__}: {e}")
            return False
        tvstick._log(f"MUSICA abrir {disp} {vid} pkg={pkg or '-'} rc={rc} salida={out[:100]!r}")
        if rc == 0 and "error" not in out.lower():
            return True
    return tvstick._abrir(url, disp)  # último recurso: YouTube web en TV Bro


def _dispositivo(donde):
    return tvstick.PROYECTOR if "proyector" in _sin(donde) else tvstick.TVSTICK


def _elegir(resultados, vetados, recientes):
    vetados = [_sin(x) for x in vetados if _sin(x)]
    buenos = [(i, t) for i, t in resultados if not any(v in _sin(t) for v in vetados)]
    nuevos = [(i, t) for i, t in buenos if i not in recientes]
    return (nuevos or buenos or [(None, "")])[0]


def poner_musica(quien: str = "", busqueda: str = "", donde: str = "tv") -> str:
    """Pone música en YouTube en la TV (se abre sola y sigue sonando). Úsala para "pon la música de Miriam" o "pon salsa".

    Args:
        quien: Nombre de una PERSONA cuyos gustos se usan ("Miriam"). Vacío si pide un artista, canción o género.
        busqueda: Artista, canción o género a buscar, por ejemplo "Soda Stereo". Vacío si usa los gustos de quien.
        donde: "tv" (por defecto) o "proyector".
    """
    pid = perfiles.actual()["id"]
    persona, vetados, nombre, sin_gustos = None, [], "", False
    consulta = busqueda.strip()
    if quien.strip():
        with _lock:
            d = _cargar()
            persona = d.get(_sin(quien))
            if not isinstance(persona, dict):
                persona = None
            if persona is None:  # coincidencia parcial: "mi" -> "miriam"
                persona = next((v for k, v in d.items() if isinstance(v, dict) and (_sin(quien) in k or k in _sin(quien))), None)
            if persona is None and not consulta:
                consulta, sin_gustos = quien.strip(), True
            if persona is not None:
                nombre, vetados = persona["nombre"], list(persona["no_gusta"])
                if not consulta:
                    if not persona["gusta"]:
                        return f"De {nombre} solo sé lo que no le gusta. Dime qué le gusta y se la pongo."
                    reciente = persona.get("reciente", [])
                    opciones = [g for g in persona["gusta"] if _sin(g) not in reciente[-len(persona["gusta"]) + 1:]]
                    consulta = random.choice(opciones or persona["gusta"])
    if not consulta:
        return "Error: dime qué música quieres o de quién."
    resultados = buscar_youtube(consulta)
    if not resultados:
        return "Error: no pude buscar en YouTube ahora. Puede ser el internet de la PC."
    with _lock:
        d = _cargar()
        rec_ids = d.get("_vistos", [])
    vid, titulo = _elegir(resultados, vetados, rec_ids)
    if not vid:
        return "Error: todo lo que encontré tiene algo que no le gusta. Pruébalo con otra búsqueda."
    disp = _dispositivo(donde)
    if not _abrir_video(vid, disp):
        return tvstick.ERROR_STICK if disp == tvstick.TVSTICK else "No pude hablar con el proyector."
    confirmado = tvstick.esperar_primer_plano(disp, PAQUETE_YT)
    with _lock:
        d = _cargar()
        d["_vistos"] = (d.get("_vistos", []) + [vid])[-30:]
        v = d.get(_sin(nombre))
        if isinstance(v, dict):
            v["reciente"] = (v.get("reciente", []) + [_sin(consulta)])[-10:]
        _guardar(d)
        if confirmado:
            ACTIVA[pid] = (disp, time.time())
    lugar = "el proyector" if disp == tvstick.PROYECTOR else "la TV"
    if not confirmado:
        return f"Mandé «{titulo[:80]}» a {lugar}, pero no logré confirmar que YouTube esté en pantalla. Conviene mirar la tele."
    for_ = f" para {nombre}" if nombre else ""
    aviso = f" No tengo gustos guardados de {quien.strip()}, así que busqué eso en YouTube." if sin_gustos else ""
    return f"Ya está sonando en {lugar}{for_}: {titulo[:80]}. Sigue sola con videos parecidos.{aviso}"


TECLAS = {
    "pausa": "KEYCODE_MEDIA_PLAY_PAUSE", "seguir": "KEYCODE_MEDIA_PLAY_PAUSE",
    "siguiente": "KEYCODE_MEDIA_NEXT", "anterior": "KEYCODE_MEDIA_PREVIOUS",
    "parar": "KEYCODE_MEDIA_STOP", "volumen_mas": "KEYCODE_VOLUME_UP",
    "volumen_menos": "KEYCODE_VOLUME_DOWN", "silencio": "KEYCODE_VOLUME_MUTE",
}


def musica_control(accion: str, donde: str = "tv") -> str:
    """Controla la música que suena en la TV.

    Args:
        accion: Una de: pausa, seguir, siguiente, anterior, parar, volumen_mas, volumen_menos, silencio.
        donde: "tv" (por defecto) o "proyector".
    """
    a = _sin(accion).replace(" ", "_")
    if a not in TECLAS:
        return "Error: acciones válidas: " + ", ".join(TECLAS)
    disp = _dispositivo(donde)
    veces = 3 if a.startswith("volumen") else 1
    ok = all(tvstick._tecla(TECLAS[a], disp) for _ in range(veces))
    return "Listo." if ok else (tvstick.ERROR_STICK if disp == tvstick.TVSTICK else "No pude hablar con el proyector.")


# --- Atajos sin modelo -------------------------------------------------------------------------

_PON = re.compile(
    r"^\s*(?:h[eé]ctor[\s,]+)?(?:por favor[\s,]+)?(?:pon|pone|ponme|ponla|reproduce|toca|quiero escuchar)\w*\s+"
    r"(?:la\s+|las\s+|algo de\s+|un poco de\s+)?(?:m[uú]sica|canciones|temas|playlist|mix)\b(?P<resto>.*)$", re.I | re.S)
_DESTINO = re.compile(
    r"\s*\b(?:en|por)\s+(?:el\s+|la\s+)?(?:proyector|tv|tele|televisor|televisi[oó]n|stick|sala)\b.*$", re.I | re.S)
_CTRL = re.compile(
    r"^\s*(?:h[eé]ctor[\s,]+)?(?:(?:por favor\s+)?)"
    r"(?P<a>pausa(?:r)?(?: la m[uú]sica)?|contin[uú]a(?: la m[uú]sica)?|reanuda\w*|seguir|siguiente(?: canci[oó]n)?|"
    r"pasa (?:a )?la siguiente|cambia(?: la canci[oó]n)?|anterior|det[eé]n(?:\w*)? la m[uú]sica|para la m[uú]sica|"
    r"quita la m[uú]sica|sube(?: el)? volumen|baja(?: el)? volumen|m[uú]sica m[aá]s (?:alta|fuerte)|silencio|mute)\b", re.I)
_MAPA = [("pausa", "pausa"), ("continu", "seguir"), ("reanud", "seguir"), ("seguir", "seguir"),
         ("siguiente", "siguiente"), ("cambia", "siguiente"), ("anterior", "anterior"),
         ("deten", "parar"), ("para la", "parar"), ("quita", "parar"), ("sube", "volumen_mas"),
         ("mas alta", "volumen_mas"), ("mas fuerte", "volumen_mas"), ("baja", "volumen_menos"),
         ("silencio", "silencio"), ("mute", "silencio")]


def atajo(texto):
    """"Pon la música de Miriam" y "pausa/siguiente" sin pasar por el modelo. Devuelve None si no aplica."""
    m = _PON.match(texto or "")
    if m:
        resto = m.group("resto")
        donde = "proyector" if re.search(r"\b(proyector|sala)\b", resto, re.I) else "tv"
        resto = _DESTINO.sub("", resto)
        resto = re.sub(r"^\s*(?:favorita\s+)?(?:de|del)\s+", "", resto, flags=re.I)
        resto = re.sub(r"^\s*para\s+(?=\w+\s*$)", "", resto, flags=re.I).strip(" .,;!?¡¿")
        if not resto:
            if perfiles.actual()["id"] == "tia":
                return "¿Qué música le pongo, mamita? Dígame un artista, un género o de quién."
            return "¿Qué música quieres? Dime un artista, un género o de quién."
        return poner_musica(quien=resto, donde=donde)
    c = _CTRL.match(texto or "")
    if c:
        pid = perfiles.actual()["id"]
        act = ACTIVA.get(pid)
        if act and time.time() - act[1] < VIGENCIA_CONTROL:  # solo si hace poco puso música
            t = _sin(c.group("a"))
            accion = next(a for k, a in _MAPA if k in t)
            return musica_control(accion, "proyector" if act[0] == tvstick.PROYECTOR else "tv")
    return None


HERRAMIENTAS = (poner_musica, musica_control, guardar_gusto_musical, olvidar_gusto_musical)
