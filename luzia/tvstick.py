import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import unicodedata

try:
    import adb_seguro
    _log = adb_seguro.log
except Exception:
    def _log(m):
        print(m, flush=True)

TVSTICK = os.environ.get("JARVIS_TVSTICK", "192.168.1.11:5555")
URL_TV = os.environ.get("JARVIS_URL_TV", "http://192.168.1.6:5000")  # IP de la PC; reservarla en el router
URL_NEGRO = os.environ.get("JARVIS_URL_NEGRO", URL_TV.rstrip("/") + "/negro")
URL_PANTALLA = URL_TV.rstrip("/") + "/?d=tv"  # ?d=tv: la página se registra como "tv"
DESBLOQUEO = os.environ.get("JARVIS_TV_OK", "1") == "1"  # 0 = no enviar el OK automático
NAVEGADOR = "com.phlox.tvwebbrowser"
PROYECTOR = os.environ.get("JARVIS_PROYECTOR", "192.168.1.12:5555")
URL_PROYECTOR = URL_TV.rstrip("/") + "/?d=proyector"
ERROR_STICK = "No pude hablar con la TV Stick. Puede estar desconectada; Alonso lo puede revisar."

# nombre -> (paquete Android TV, alias que se entienden). "youtube music" va antes que "youtube".
APPS = {
    "youtube music": (os.environ.get("JARVIS_YTMUSIC_PAQUETE", "com.google.android.youtube.tvmusic"), ("youtube music",)),
    "youtube": (os.environ.get("JARVIS_YT_PAQUETE", "com.google.android.youtube.tv"), ("youtube", "you tube")),
    "netflix": (os.environ.get("JARVIS_NETFLIX_PAQUETE", "com.netflix.ninja"), ("netflix",)),
    "prime video": (os.environ.get("JARVIS_PRIME_PAQUETE", "com.amazon.amazonvideo.livingroom"), ("prime video", "prime", "amazon")),
    "spotify": (os.environ.get("JARVIS_SPOTIFY_PAQUETE", "com.spotify.tv.android"), ("spotify",)),
    "disney": (os.environ.get("JARVIS_DISNEY_PAQUETE", "com.disney.disneyplus"), ("disney", "disney plus")),
}

REGLAS = (
    "TV: tv_stick_mostrar solo muestra la página de Héctor en la pantalla; nunca la uses para abrir apps. "
    "Para abrir YouTube, Netflix, Prime Video, Spotify o Disney usa tv_abrir_app. Para música usa poner_musica. "
    "Nunca respondas describiendo lo que hay en pantalla cuando te piden abrir algo. "
    "No digas Listo ni que algo quedó hecho hasta que una herramienta lo confirme en este mismo turno; "
    "si no hay herramienta para lo pedido, o devuelve Error o no confirma, dilo tal cual. "
)


def _adb_en_ruta(disp: str, adb: str) -> bool:
    """Deja `disp` conectado por ADB. Si el servidor ADB está colgado o el aparato figura offline, lo reinicia.

    Intentos: (1) ya está en estado «device»; (2) adb connect; (3) disconnect + connect (limpia el estado «offline»);
    (4) kill-server + connect (el servidor adb de la PC puede haberse quedado atascado tras suspender/reiniciar)."""
    def estado():
        try:
            e = subprocess.run([adb, "-s", disp, "get-state"], capture_output=True, text=True, timeout=4)
            return e.stdout.strip()
        except Exception:
            return ""

    if estado() == "device":
        return True
    pasos = (
        [[adb, "connect", disp]],
        [[adb, "disconnect", disp], [adb, "connect", disp]],
        [[adb, "kill-server"], [adb, "start-server"], [adb, "connect", disp]],
    )
    for cmds in pasos:
        for c in cmds:
            try:
                subprocess.run(c, capture_output=True, text=True, timeout=8)
            except Exception as e:
                _log(f"TVSTICK {' '.join(c[1:])} error {type(e).__name__}")
        time.sleep(0.5)
        if estado() == "device":
            return True
    return False


def _tecla(tecla: str, disp: str = None) -> bool:
    disp = disp or TVSTICK
    adb = shutil.which("adb")
    if not adb:
        _log(f"TVSTICK {tecla} sin adb instalado")
        return False
    try:
        if not _adb_en_ruta(disp, adb):
            _log(f"TVSTICK {disp} {tecla} sin conexión ADB (no responde en la red; ver diagnostico_tv.py)")
            return False
        r = subprocess.run([adb, "-s", disp, "shell", "input", "keyevent", tecla],
                           capture_output=True, text=True, timeout=10)
    except Exception as e:
        _log(f"TVSTICK {tecla} error {type(e).__name__}: {e}")
        return False
    salida = (r.stdout + r.stderr).strip()
    ok = r.returncode == 0 and "error" not in salida.lower() and "offline" not in salida.lower()
    _log(f"TVSTICK {disp} {tecla} codigo={r.returncode} ok={ok} salida={salida[:120]!r}")
    return ok


def tv_stick_conectar(disp: str = None) -> str:
    """Conecta con la TV Stick (o con el proyector si se pasa su dirección) por ADB y comprueba que responde."""
    disp = disp or TVSTICK
    nombre = "el proyector" if disp == PROYECTOR else "la TV Stick"
    adb = shutil.which("adb")
    if not adb:
        _log("TVSTICK conectar sin adb instalado")
        return "No tengo adb instalado en la PC. Alonso lo puede revisar."
    try:
        ok = _adb_en_ruta(disp, adb)
        e = subprocess.run([adb, "-s", disp, "get-state"], capture_output=True, text=True, timeout=8)
        c = subprocess.run([adb, "connect", disp], capture_output=True, text=True, timeout=8)
    except Exception as ex:
        _log(f"TVSTICK conectar error {type(ex).__name__}: {ex}")
        return f"No pude hablar con {nombre}. Puede estar apagado o desconectado de la red; Alonso lo puede revisar."
    conexion = (c.stdout + c.stderr).strip()
    estado = (e.stdout + e.stderr).strip()
    _log(f"TVSTICK conectar {disp} ok={ok} connect={conexion[:100]!r} estado={estado[:80]!r}")
    if ok or estado == "device":
        return f"Listo, ya estoy conectado a {nombre}."
    if "unauthorized" in (conexion + estado).lower():
        return f"{nombre.capitalize()} me pide permiso. Hay que aceptar el cartel de depuración en su pantalla; Alonso lo puede revisar."
    return f"No pude hablar con {nombre}. Puede estar apagado o desconectado de la red; Alonso lo puede revisar."


def _cerrar(disp: str = None):
    """Mata TV Bro por completo para que no se acumulen páginas abiertas."""
    disp = disp or TVSTICK
    try:
        r = subprocess.run([shutil.which("adb"), "-s", disp, "shell", "am", "force-stop", NAVEGADOR],
                           capture_output=True, text=True, timeout=10)
        _log(f"TVSTICK cerrar {disp} codigo={r.returncode}")
    except Exception as e:
        _log(f"TVSTICK cerrar error {type(e).__name__}: {e}")
    time.sleep(0.5)


def _abrir(url: str, disp: str = None) -> bool:
    """Despierta el dispositivo (si dormía) y abre la dirección en TV Bro."""
    disp = disp or TVSTICK
    if not _tecla("KEYCODE_WAKEUP", disp):
        return False
    _cerrar(disp)
    try:
        r = subprocess.run([shutil.which("adb"), "-s", disp, "shell", "am", "start", "-a",
                            "android.intent.action.VIEW", "-d", url,
                            "-p", "com.phlox.tvwebbrowser"],
                           capture_output=True, text=True, timeout=10)
    except Exception as e:
        _log(f"TVSTICK abrir error {type(e).__name__}: {e}")
        return False
    _log(f"TVSTICK abrir {disp} {url} codigo={r.returncode} salida={(r.stdout + r.stderr).strip()[:120]!r}")
    return r.returncode == 0


def _desbloquear_audio(disp: str = None):
    """Un OK por ADB cuenta como toque en la página y desbloquea el audio de TV Bro (sin bloquear la respuesta)."""
    if DESBLOQUEO:
        threading.Timer(8, _tecla, ["KEYCODE_DPAD_CENTER", disp]).start()


def tv_stick_encender() -> str:
    """Enciende la tele de la TV Stick: despierta la stick y muestra a Héctor en pantalla. No sirve para la TV LG."""
    if _abrir(URL_PANTALLA):
        _desbloquear_audio()
        return "Listo, ya está prendida la pantalla de la TV Stick."
    return ERROR_STICK


def tv_stick_apagar() -> str:
    """Apaga la pantalla de la TV Stick dejándola en negro, sin apagar la stick (dormirla le corta el wifi). No sirve para la TV LG."""
    if _abrir(URL_NEGRO):
        return "Dejé la pantalla en negro. La tele sigue prendida: para apagarla del todo use su control remoto."
    return ERROR_STICK


def tv_stick_mostrar() -> str:
    """Muestra SOLO la página de Héctor en la pantalla de la TV Stick Xiaomi. No abre YouTube ni otras apps (para eso está tv_abrir_app). No sirve para la TV LG."""
    if _abrir(URL_PANTALLA):
        _desbloquear_audio()
        return "Ya estoy en la pantalla de la TV Stick."
    return ERROR_STICK


def proyector_mostrar() -> str:
    """Muestra a Héctor en el proyector (tv sala) y el audio sale por allí."""
    if _abrir(URL_PROYECTOR, PROYECTOR):
        _desbloquear_audio(PROYECTOR)
        return "Listo, ya estoy en el proyector. El audio sale por allí."
    return "No pude hablar con el proyector. Puede estar desconectado."


def proyector_volver() -> str:
    """Devuelve el audio y deja el proyector en el inicio de Android."""
    _cerrar(PROYECTOR)
    if _tecla("KEYCODE_HOME", PROYECTOR):
        return "Listo, volví. El proyector quedó en el inicio."
    return "No pude hablar con el proyector, así que no sé si salí de allí."


def _sin(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn").strip()


def _shell(disp, comando, timeout=10):
    r = subprocess.run([shutil.which("adb"), "-s", disp, "shell", comando],
                       capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()


def _instalada(disp, paquete):
    try:
        rc, out = _shell(disp, f"pm list packages {shlex.quote(paquete)}")
    except Exception as e:
        _log(f"TVSTICK instalada error {type(e).__name__}: {e}")
        return False
    return f"package:{paquete}" in out.split()


def en_primer_plano(disp, paquete):
    """True si la app con ese paquete tiene el foco en la pantalla del dispositivo."""
    try:
        rc, out = _shell(disp, "dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'")
    except Exception as e:
        _log(f"TVSTICK foco error {type(e).__name__}: {e}")
        return False
    return paquete in out


def esperar_primer_plano(disp, paquete, segundos=6):
    for _ in range(segundos):
        time.sleep(1)
        if en_primer_plano(disp, paquete):
            return True
    return False


def tv_abrir_app(app: str, donde: str = "tv") -> str:
    """Abre una app de la TV (YouTube, YouTube Music, Netflix, Prime Video, Spotify, Disney) en la TV Stick o en el proyector y confirma que quedó en pantalla.

    Args:
        app: Nombre de la app, por ejemplo "youtube".
        donde: "tv" (TV Stick, por defecto) o "proyector".
    """
    clave = _sin(app)
    nombre = next((n for n, (_, alias) in APPS.items() if clave == n or clave in alias), None)
    if nombre is None:
        return "Error: no conozco esa app. Puedo abrir: " + ", ".join(APPS) + "."
    paquete = APPS[nombre][0]
    disp = PROYECTOR if "proyector" in _sin(donde) else TVSTICK
    lugar = "el proyector" if disp == PROYECTOR else "la TV Stick"
    if not shutil.which("adb"):
        return "No tengo adb instalado en la PC. Alonso lo puede revisar."
    if not _tecla("KEYCODE_WAKEUP", disp):
        return ERROR_STICK if disp == TVSTICK else "No pude hablar con el proyector. Puede estar desconectado."
    if not _instalada(disp, paquete):
        _log(f"TVSTICK app {nombre} no instalada en {disp} paquete={paquete}")
        return f"Error: no encuentro {nombre} instalada en {lugar}."
    for categoria in ("android.intent.category.LEANBACK_LAUNCHER", "android.intent.category.LAUNCHER"):
        try:
            rc, out = _shell(disp, f"monkey -p {shlex.quote(paquete)} -c {categoria} 1")
        except Exception as e:
            _log(f"TVSTICK app {nombre} error {type(e).__name__}: {e}")
            return "No pude abrirla: falló la orden a " + lugar + "."
        _log(f"TVSTICK app {nombre} {disp} {categoria.rsplit('.', 1)[-1]} rc={rc} salida={out[:100]!r}")
        if esperar_primer_plano(disp, paquete):
            return f"Listo, {nombre} está abierto en {lugar}."
    return f"Mandé la orden, pero {nombre} no apareció en pantalla en {lugar}. Puede tener un cartel pendiente; Alonso lo puede revisar."


_VERBO_APP = re.compile(r"\b(abr\w*|lanz\w*|inici\w*|ejecut\w*|pon|pone|ponme|poner)\b")
_MEDIA = re.compile(r"\b(musica|cancion\w*|playlist|mix|temas)\b")


def atajo_app(texto):
    """"Abre YouTube en la TV Stick" sin pasar por el modelo. Devuelve None si no es abrir una app."""
    n = _sin(texto)
    if not _VERBO_APP.search(n) or _MEDIA.search(n):
        return None
    for nombre, (_, alias) in APPS.items():
        if any(re.search(rf"\b{re.escape(a)}\b", n) for a in alias):
            return tv_abrir_app(nombre, "proyector" if re.search(r"\b(proyector|sala)\b", n) else "tv")
    return None


# tv_stick_conectar NO va aquí: la usa frases.py directamente. Si el modelo la tuviera, chocaría con el
# flujo de adb_seguro (busca mis TV y proyectores / conéctate al N) y diría que conectó sin haberlo hecho.
HERRAMIENTAS = (tv_stick_encender, tv_stick_apagar, tv_stick_mostrar, tv_abrir_app)
