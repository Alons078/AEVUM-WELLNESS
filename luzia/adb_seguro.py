import datetime, ipaddress, json, re, socket, subprocess, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parent
LOG = BASE / "hector_log.txt"
ESTADO = BASE / "desactivados.json"
RESPALDOS = BASE / "respaldos"
BLOQUEADOS = ("com.google", "com.android", "android")
PERMITIDAS = ("buscar", "conectar", "listar", "respaldo", "instalar", "desinstalar", "desactivar", "reactivar", "restaurar")
MAX_LOTE = 3
DEVICE = ""
HALLADOS = []

_lock = threading.RLock()
pendientes = {}
_nuevos = []


def log(m):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {m}\n")


def ver_log(n=30):
    try:
        with open(LOG, encoding="utf-8") as f:
            return "".join(f.readlines()[-n:])
    except FileNotFoundError:
        return ""


def adb(args, timeout=60):
    cmd = ["adb"] + (["-s", DEVICE] if DEVICE else []) + args
    log("CMD " + " ".join(cmd))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        rc, out, err = r.returncode, r.stdout.strip(), r.stderr.strip()
    except FileNotFoundError:
        rc, out, err = -1, "", "adb no está instalado"
    except subprocess.TimeoutExpired:
        rc, out, err = -1, "", "adb tardó demasiado"
    log(f"RC {rc} OUT {out[:500]} ERR {err[:500]}")
    return rc, out, err


def _res(rc, out, err):
    texto = out or err or "sin salida"
    falla = rc != 0 or texto.lower().startswith(("failure", "failed", "error", "exception"))
    return ("ERROR: " if falla else "OK: ") + texto


def _fallo(r):
    return r.startswith("ERROR")


def pkg_ok(p):
    p = p.strip().lower()
    if not re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+)+", p):
        return False
    return not any(p == b or p.startswith(b + ".") for b in BLOQUEADOS)


def _leer_estado():
    try:
        d = json.loads(ESTADO.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    if isinstance(d, list):
        d = {"desactivados": d}
    d.setdefault("desactivados", [])
    d.setdefault("desinstalados", [])
    return d


def _guardar_estado(d):
    ESTADO.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def _conectar(ip):
    global DEVICE
    host, _, puerto = ip.strip().partition(":")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return "ERROR: IP no válida"
    if puerto and not puerto.isdigit():
        return "ERROR: puerto no válido"
    dev = f"{host}:{puerto or 5555}"
    rc, out, err = adb(["connect", dev])
    bajo = out.lower()
    if rc == 0 and "connected to" in bajo and "failed" not in bajo:
        DEVICE = dev
    else:
        rc = rc or 1
    return _res(rc, out, err)


def _ip_local():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def _abierto(ip, puerto=5555):
    try:
        with socket.create_connection((ip, puerto), timeout=0.3):
            return True
    except OSError:
        return False


def _nombre(ip):
    dev = f"{ip}:5555"
    try:
        c = subprocess.run(["adb", "connect", dev], capture_output=True, text=True, timeout=4)
        log(f"BUSCAR connect {dev}: {c.stdout.strip()[:200]}")
        datos = []
        for prop in ("ro.product.brand", "ro.product.model"):
            r = subprocess.run(["adb", "-s", dev, "shell", "getprop", prop], capture_output=True, text=True, timeout=4)
            if r.returncode != 0 or "unauthorized" in (r.stderr + r.stdout).lower():
                return "sin nombre (acepta el aviso de autorización en la pantalla de esa TV y vuelve a buscar)"
            datos.append(r.stdout.strip())
        return " ".join(x for x in datos if x) or "sin nombre"
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "sin respuesta"


def _buscar():
    mi = _ip_local()
    if not mi:
        return "ERROR: no pude saber en qué red está este equipo"
    base = mi.rsplit(".", 1)[0]
    ips = [f"{base}.{i}" for i in range(1, 255) if f"{base}.{i}" != mi]
    with ThreadPoolExecutor(64) as ex:
        res = list(ex.map(_abierto, ips))
    hallados = [ip for ip, ok in zip(ips, res) if ok]
    HALLADOS[:] = hallados
    log(f"BUSCAR red {base}.x hallados={hallados}")
    if not hallados:
        return (f"OK: no encontré dispositivos con ADB en {base}.x. Revisa que la depuración por red esté "
                "activada en la TV o proyector y que estén en el mismo WiFi que este equipo.")
    with ThreadPoolExecutor(8) as ex:
        nombres = list(ex.map(_nombre, hallados))
    return "OK: dispositivos encontrados:\n" + "\n".join(f"{n}. {ip} - {nm}" for n, (ip, nm) in enumerate(zip(hallados, nombres), 1))


def _listar(filtro=""):
    filtro = filtro.strip().lower()
    if filtro and not re.fullmatch(r"[a-z0-9_.]{2,40}", filtro):
        return "ERROR: filtro no válido"
    rc, out, err = adb(["shell", "pm", "list", "packages"] + ([] if filtro else ["-3"]))
    if rc != 0:
        return _res(rc, out, err)
    nombres = sorted(l.replace("package:", "").strip() for l in out.splitlines())
    if filtro:
        nombres = [n for n in nombres if filtro in n.lower()]
    if not nombres:
        return "OK: no hay paquetes que coincidan"
    return "OK: " + "\n".join(nombres[:80])


def _respaldo():
    rc1, pk, err1 = adb(["shell", "pm", "list", "packages", "-f"])
    rc2, pr, err2 = adb(["shell", "getprop"])
    if rc1 != 0 or rc2 != 0 or not pk:
        return "ERROR: no pude leer el dispositivo. " + (err1 or err2)
    RESPALDOS.mkdir(exist_ok=True)
    ts = f"{datetime.datetime.now():%Y%m%d_%H%M%S}"
    (RESPALDOS / f"paquetes_{ts}.txt").write_text(pk, encoding="utf-8")
    (RESPALDOS / f"props_{ts}.txt").write_text(pr, encoding="utf-8")
    return f"OK: respaldo guardado ({ts})"


_ult_resp = 0


def _respaldo_reciente():
    global _ult_resp
    if time.time() - _ult_resp < 600:
        return "OK: respaldo reciente"
    r = _respaldo()
    if not _fallo(r):
        _ult_resp = time.time()
    return r


def _instalar(ruta):
    if isinstance(ruta, list):
        return _res(*adb(["install-multiple", "-r"] + ruta, timeout=600))
    p = Path(ruta).expanduser().resolve()
    return _res(*adb(["install", "-r", str(p)], timeout=300))


def _desinstalar(lote):
    est, res = _leer_estado(), []
    for p in lote:
        r = _res(*adb(["shell", "pm", "uninstall", "--user", "0", p]))
        if not _fallo(r) and p not in est["desinstalados"]:
            est["desinstalados"].append(p)
        res.append(f"{p}: {r}")
    _guardar_estado(est)
    return "\n".join(res)


def _desactivar(lote):
    est, res = _leer_estado(), []
    for p in lote:
        r = _res(*adb(["shell", "pm", "disable-user", "--user", "0", p]))
        if not _fallo(r) and p not in est["desactivados"]:
            est["desactivados"].append(p)
        res.append(f"{p}: {r}")
    _guardar_estado(est)
    return "\n".join(res)


def _reactivar(lote):
    est, res = _leer_estado(), []
    for p in lote:
        if p in est["desinstalados"]:
            r = _res(*adb(["shell", "cmd", "package", "install-existing", "--user", "0", p]))
        else:
            r = _res(*adb(["shell", "pm", "enable", p]))
        if not _fallo(r):
            est["desactivados"] = [x for x in est["desactivados"] if x != p]
            est["desinstalados"] = [x for x in est["desinstalados"] if x != p]
        res.append(f"{p}: {r}")
    _guardar_estado(est)
    return "\n".join(res)


def _restaurar():
    est = _leer_estado()
    todo = est["desactivados"] + [p for p in est["desinstalados"] if p not in est["desactivados"]]
    if not todo:
        return "OK: no hay nada que restaurar"
    return _reactivar(todo)


def _limpiar():
    for k in [k for k, v in pendientes.items() if time.time() - v["t"] > 600]:
        pendientes.pop(k, None)


def _pedir(accion, args, frase):
    with _lock:
        _limpiar()
        id = uuid.uuid4().hex[:8]
        pendientes[id] = {"accion": accion, "args": args, "frase": frase, "t": time.time()}
        _nuevos.append(id)
    log(f"PENDIENTE {id} {accion} {args}")
    return ("Falta la confirmación de Alonso. En la pantalla ya le aparece esta explicación con botones Sí/No: "
            f"«{frase}». No repitas la acción; espera su respuesta.")


def tomar_nuevos():
    with _lock:
        ids, _nuevos[:] = list(_nuevos), []
        return [{"id": i, "tipo": "adb", "texto": pendientes[i]["frase"]} for i in ids if i in pendientes]


def confirmar(id, ok):
    with _lock:
        p = pendientes.pop(id, None)
        if not p:
            return "Esa confirmación ya no existe."
        if not ok:
            log(f"CANCELADO {id} {p['accion']}")
            return "Cancelado, no cambié nada."
        log(f"CONFIRMADO {id} {p['accion']} {p['args']}")
        r = _respaldo_reciente()
        if _fallo(r):
            return "No cambié nada porque falló el respaldo previo. " + r
        acc, a = p["accion"], p["args"]
        if acc == "instalar":
            return _instalar(a)
        if acc == "desinstalar":
            return _desinstalar(a)
        if acc == "desactivar":
            return _desactivar(a)
        if acc == "reactivar":
            return _reactivar(a)
        if acc == "restaurar":
            return _restaurar()
        return "acción no permitida"


def _lote(paquetes):
    lote = list(dict.fromkeys(x.strip() for x in re.split(r"[,;\s]+", paquetes or "") if x.strip()))
    if not lote:
        return None, "ERROR: falta indicar paquetes"
    if len(lote) > MAX_LOTE:
        return None, f"ERROR: máximo {MAX_LOTE} paquetes por lote"
    malos = [p for p in lote if not pkg_ok(p)]
    if malos:
        log(f"BLOQUEADO paquetes {malos}")
        return None, "ERROR: paquete bloqueado o no válido: " + ", ".join(malos)
    return lote, ""


def adb_ejecutar(accion: str, ip: str = "", ruta: str = "", paquetes: str = "", filtro: str = "") -> str:
    """Controla el dispositivo Android por ADB. Es la única vía permitida para usar ADB.

    Args:
        accion: buscar, conectar, listar, respaldo, instalar, desinstalar, desactivar, reactivar o restaurar. "buscar" encuentra en la red las TV o proyectores con ADB abierto y devuelve la lista con IP y nombre.
        ip: IP del dispositivo (solo para conectar).
        ruta: ruta del archivo .apk, o de una carpeta con varios .apk de una misma app (base y partes), solo para instalar.
        paquetes: nombres de paquete separados por coma, máximo 3 (desinstalar, desactivar, reactivar).
        filtro: texto a buscar en los nombres de paquete (solo listar). Vacío lista solo las apps instaladas por el usuario; con texto, busca también entre las del sistema, por ejemplo la marca del proyector.

    Returns:
        El resultado, o aviso de que falta la confirmación del usuario.
    """
    accion = (accion or "").strip().lower()
    if accion not in PERMITIDAS:
        log(f"BLOQUEADO {accion}")
        return "ERROR: acción no permitida"
    log(f"ACCION {accion} ip={ip} ruta={ruta} paquetes={paquetes} filtro={filtro}")
    with _lock:
        if accion == "buscar":
            return _buscar()
        if accion == "conectar":
            return _conectar(ip)
        if accion == "listar":
            return _listar(filtro)
        if accion == "respaldo":
            return _respaldo()
        if not DEVICE:
            return "ERROR: no hay ninguna TV conectada. Dile a Alonso que primero diga «busca mis TV y proyectores» y luego «conéctate al» número de la lista."
        dest = DEVICE
        if accion == "instalar":
            p = Path(ruta).expanduser().resolve()
            if p.is_dir():
                archivos = sorted(str(x) for x in p.glob("*.apk") if x.is_file())
                if not archivos:
                    return "ERROR: esa carpeta no tiene archivos .apk"
                if len(archivos) > 15:
                    return f"ERROR: la carpeta tiene {len(archivos)} .apk, el máximo es 15. Deja solo base, la de arm64 y el idioma."
                nombres = ", ".join(Path(x).name for x in archivos)
                return _pedir(accion, archivos, f"Voy a instalar una app de {len(archivos)} partes ({nombres}) en {dest}. Se puede desinstalar después. Antes hago un respaldo.")
            if p.suffix.lower() != ".apk" or not p.is_file():
                return "ERROR: APK no válido (si es .apkm, descomprímelo y dame la carpeta con los .apk)"
            return _pedir(accion, str(p), f"Voy a instalar {p.name} en {dest}. Se puede desinstalar después. Antes hago un respaldo.")
        if accion == "restaurar":
            est = _leer_estado()
            n = len(set(est["desactivados"]) | set(est["desinstalados"]))
            return _pedir(accion, None, f"Voy a reactivar o recuperar las {n} apps que Héctor desactivó o desinstalló en {dest}. Antes hago un respaldo.")
        lote, error = _lote(paquetes)
        if error:
            return error
        nombres = ", ".join(lote)
        frases = {
            "desinstalar": f"Voy a desinstalar {nombres} solo para tu usuario en {dest}. Se puede recuperar. Antes hago un respaldo.",
            "desactivar": f"Voy a desactivar {nombres} en {dest}. Se puede reactivar. Antes hago un respaldo.",
            "reactivar": f"Voy a reactivar {nombres} en {dest}. Antes hago un respaldo.",
        }
        return _pedir(accion, lote, frases[accion])


def atajo(texto):
    t = (texto or "").lower()
    if (re.search(r"\b(busca|buscar|encuentra|encontrar|escanea|escanear)\w*", t)
            and re.search(r"\b(tv|tvs|tele|teles|televisor\w*|proyector\w*|dispositivos|chromecast)\b", t)
            and not re.search(r"\bapps?\b|paquete|apk", t)):
        r = adb_ejecutar("buscar")
        return r + ("\n\n¿A cuál quieres conectarte? Dime el número o la IP." if HALLADOS else "")
    if re.search(r"\bcon[eé]ct\w*", t):
        ip = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", t)
        if ip:
            return adb_ejecutar("conectar", ip=ip.group(1))
        n = re.search(r"\b(\d{1,2})\b", t)
        if n and 1 <= int(n.group(1)) <= len(HALLADOS):
            return adb_ejecutar("conectar", ip=HALLADOS[int(n.group(1)) - 1])
        if HALLADOS:
            return f"No entendí cuál. Dime el número de la lista (1 a {len(HALLADOS)}) o la IP."
    return None


ejecutar = adb_ejecutar
HERRAMIENTAS = (adb_ejecutar,)
REGLAS = (
    "Para tocar el dispositivo Android usa SOLO la herramienta adb_ejecutar; nunca comandos adb ni subprocess. "
    "Las acciones que cambian algo piden confirmación a Alonso con botones: no repitas la acción ni pidas el sí por texto. "
    "Si Alonso no dice con qué TV o proyector, usa la acción buscar, muéstrale la lista numerada con IP y nombre, "
    "pregúntale cuál quiere y solo entonces usa conectar con esa IP. Nunca elijas tú el dispositivo. "
    "Cuando una acción quede pendiente, dile en una frase simple qué se hará y espera. "
)


def con_reintentos(fn, intentos=5, espera=3):
    for i in range(1, intentos + 1):
        t = time.time()
        try:
            r = fn()
            log(f"INTENTO {i} {time.time()-t:.0f}s RESP {str(r)[:200]!r}")
            if r and str(r).strip():
                return r
            log(f"INTENTO {i} VACIO")
        except Exception as e:
            log(f"INTENTO {i} ERROR {type(e).__name__}: {e}")
        time.sleep(espera)
    log("FALLO tras reintentos")
    return None
