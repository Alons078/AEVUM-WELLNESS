"""Mapas locales (PMTiles) para las apps de Héctor: crear, ver estado, listar y borrar.

Configuración (variables de entorno):
    JARVIS_PMTILES_FUENTE  dirección del .pmtiles mundial de Protomaps (obligatoria para crear)
    JARVIS_PMTILES_BIN     ruta del programa pmtiles (por defecto "pmtiles")
"""
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid

import acciones
import jarvis

MAPAS = jarvis.BASE / "apps" / "_mapas"
INDICE = MAPAS / "indice.json"
FUENTE = os.environ.get("JARVIS_PMTILES_FUENTE", "")
BIN = os.environ.get("JARVIS_PMTILES_BIN", "pmtiles")
UA = {"User-Agent": "HectorLocal/1.0 (asistente personal)"}
MAX_RADIO_KM = 200
ESTADO = {}  # nombre -> estado de la última descarga
_ocupado = threading.Lock()  # una descarga a la vez
_idx_lock = threading.Lock()

REGLAS = (
    "MAPAS LOCALES: para crear un mapa usa crear_mapa; corre en segundo plano y tarda minutos, así que "
    "di el tamaño aproximado y que pregunte después con estado_mapas, no esperes. Para liberar espacio usa "
    "listar_mapas y luego borrar_mapa: solo pide el borrado y el usuario lo confirma con un botón; "
    "no digas que ya se borró. "
)
REGLAS_APP = (
    "MAPAS EN APPS: no escribas un mapa desde cero. Ya existe la app mapa-3d en {url}/mapa-3d/ con el mapa "
    "local en 3D; dile que la abra (para un mapa concreto, agregar ?mapa=nombre). Si no hay mapas, usa "
    "crear_mapa primero. Solo modifica esa app si piden un cambio concreto, y léela antes. "
)


def _slug(s):
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40] or "mapa"


def _tam(n):
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _indice():
    try:
        return json.loads(INDICE.read_text(encoding="utf-8"))
    except Exception:
        return []


def sincronizar_indice(nuevo=None):
    """Deja en indice.json solo los mapas que existen en disco (y agrega `nuevo` si se da)."""
    with _idx_lock:
        MAPAS.mkdir(parents=True, exist_ok=True)
        lista = [e for e in _indice() if (MAPAS / e.get("archivo", "")).is_file()
                 and not (nuevo and e["archivo"] == nuevo["archivo"])]
        if nuevo:
            lista.append(nuevo)
        tmp = INDICE.with_suffix(".tmp")
        tmp.write_text(json.dumps(lista, ensure_ascii=False), encoding="utf-8")
        tmp.replace(INDICE)


def _geocodificar(lugar):
    q = urllib.parse.urlencode({"name": lugar.split(",")[0].strip(), "count": 1, "language": "es"})
    req = urllib.request.Request("https://geocoding-api.open-meteo.com/v1/search?" + q, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        res = json.loads(r.read().decode("utf-8")).get("results") or []
    if not res:
        return None
    r0 = res[0]
    desc = ", ".join(x for x in (r0.get("name"), r0.get("admin1"), r0.get("country")) if x)
    return r0["latitude"], r0["longitude"], desc


def _trabajo(nombre, cmd, part, destino, entrada):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("JARVIS_TOKEN") and k != "JARVIS_CORREO_CLAVE"}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, env=env, stdin=subprocess.DEVNULL)
        if r.returncode == 0 and part.is_file():
            part.replace(destino)
            entrada["bytes"] = destino.stat().st_size
            sincronizar_indice(entrada)
            ESTADO[nombre].update(estado="listo", fin=time.time(), bytes=entrada["bytes"])
        else:
            cola = ((r.stderr or "") + (r.stdout or "")).strip()[-300:]
            ESTADO[nombre].update(estado="error", fin=time.time(), mensaje=f"pmtiles terminó con código {r.returncode}: {cola}")
    except subprocess.TimeoutExpired:
        ESTADO[nombre].update(estado="error", fin=time.time(), mensaje="pasó de 1 hora y lo cancelé")
    except Exception as e:
        ESTADO[nombre].update(estado="error", fin=time.time(), mensaje=f"{type(e).__name__}: {e}")
    finally:
        part.unlink(missing_ok=True)
        _ocupado.release()


def crear_mapa(lugar: str, radio_km: int = 25, zoom_max: int = 15) -> str:
    """Crea un mapa local (calles y edificios en 3D) de una zona, para usarlo sin internet. Tarda minutos y corre en segundo plano.

    Args:
        lugar: Ciudad o barrio, por ejemplo "Río de Janeiro".
        radio_km: Radio de la zona en km, de 5 a 200. 25 cubre una ciudad grande.
        zoom_max: Detalle máximo, de 10 a 15. 15 es el más detallado; cada nivel menos pesa mucho menos.
    """
    if not FUENTE:
        return "Error: falta configurar JARVIS_PMTILES_FUENTE (dirección del mapa mundial de Protomaps). Avísale a Alonso."
    exe = shutil.which(BIN)
    if not exe:
        return f"Error: no encuentro el programa '{BIN}'. Alonso debe instalar pmtiles."
    radio = max(5, min(int(radio_km or 25), MAX_RADIO_KM))
    zoom = max(10, min(int(zoom_max or 15), 15))
    try:
        geo = _geocodificar(lugar)
    except Exception as e:
        return f"No pude buscar ese lugar: {e}"
    if not geo:
        return f"No encontré '{lugar}'. Prueba con el nombre de la ciudad."
    lat, lon, desc = geo
    nombre = _slug(lugar)
    MAPAS.mkdir(parents=True, exist_ok=True)
    destino = MAPAS / f"{nombre}.pmtiles"
    if destino.exists():
        return f"Ya existe el mapa {nombre}. Hay que borrarlo antes (borrar_mapa) o pedir otro lugar."
    est_mb = max(5, (2 * radio) ** 2 * 0.07 * 3.5 ** (zoom - 15))
    libre = shutil.disk_usage(MAPAS).free
    if libre < max(est_mb * 2, 500) * 1e6:
        return (f"No alcanza el espacio: quedan {_tam(libre)} y el mapa pesaría unos {est_mb:.0f} MB. "
                "Se puede bajar el radio o el zoom, o borrar mapas con borrar_mapa.")
    if not _ocupado.acquire(blocking=False):
        return "Ya hay un mapa descargándose. Espera a que termine (estado_mapas)."
    dlat = radio / 111.0
    dlon = radio / (111.0 * max(0.2, math.cos(math.radians(lat))))
    bbox = f"{lon - dlon:.5f},{lat - dlat:.5f},{lon + dlon:.5f},{lat + dlat:.5f}"
    part = destino.with_name(destino.name + ".part")
    cmd = [exe, "extract", FUENTE, str(part), f"--bbox={bbox}", f"--maxzoom={zoom}"]
    entrada = {"nombre": nombre, "archivo": destino.name, "lugar": desc, "lat": lat, "lon": lon,
               "radio_km": radio, "zoom_max": zoom}
    ESTADO[nombre] = {"estado": "descargando", "inicio": time.time(), "est_mb": est_mb, "part": str(part)}
    threading.Thread(target=_trabajo, args=(nombre, cmd, part, destino, entrada), daemon=True).start()
    return (f"Empecé a crear el mapa '{nombre}' ({desc}, radio {radio} km, zoom {zoom}). Pesará unos "
            f"{est_mb:.0f} MB (cálculo aproximado) y tarda unos minutos. Se puede preguntar cómo va con estado_mapas.")


def estado_mapas() -> str:
    """Dice cómo van las descargas de mapas locales, la en curso y las recientes."""
    if not ESTADO:
        return "No hay descargas de mapas en curso ni recientes."
    filas = []
    for n, e in ESTADO.items():
        if e["estado"] == "descargando":
            p = e.get("part")
            hecho = os.path.getsize(p) if p and os.path.isfile(p) else 0
            filas.append(f"- {n}: descargando hace {(time.time() - e['inicio']) / 60:.0f} min, "
                         f"lleva {_tam(hecho)} de unos {e['est_mb']:.0f} MB estimados")
        elif e["estado"] == "listo":
            filas.append(f"- {n}: listo, pesa {_tam(e['bytes'])}")
        else:
            filas.append(f"- {n}: falló ({e.get('mensaje', '')})")
    return "\n".join(filas)


def listar_mapas() -> str:
    """Lista los mapas locales con su tamaño y dice cuánto espacio libre queda en el disco."""
    MAPAS.mkdir(parents=True, exist_ok=True)
    datos = {e.get("archivo"): e for e in _indice()}
    filas = []
    for f in sorted(MAPAS.glob("*.pmtiles")):
        e = datos.get(f.name, {})
        extra = f", radio {e['radio_km']} km, zoom {e['zoom_max']}" if e else ""
        filas.append(f"- {f.stem}: {_tam(f.stat().st_size)}{extra}")
    libre = _tam(shutil.disk_usage(MAPAS).free)
    if not filas:
        return f"No hay mapas locales. Espacio libre en el disco: {libre}."
    return "\n".join(filas) + f"\nEspacio libre en el disco: {libre}."


def borrar_mapa(nombre: str) -> str:
    """Pide borrar un mapa local para liberar espacio. No borra: el usuario debe confirmarlo con un botón.

    Args:
        nombre: Nombre del mapa, como aparece en listar_mapas, por ejemplo "rio-de-janeiro".
    """
    clave = _slug(re.sub(r"\.pmtiles$", "", nombre or "", flags=re.I))
    if ESTADO.get(clave, {}).get("estado") == "descargando":
        return "Ese mapa todavía se está descargando; hay que esperar a que termine."
    archivo = MAPAS / f"{clave}.pmtiles"
    if not archivo.is_file():
        return f"No existe el mapa '{nombre}'. Usa listar_mapas para ver cuáles hay."
    id = uuid.uuid4().hex[:8]
    acciones.pendientes[id] = ("mapa", str(archivo.relative_to(jarvis.BASE)))
    acciones.nuevos.append({"id": id, "tipo": "mapa",
                            "ruta": f"el mapa {clave} ({_tam(archivo.stat().st_size)}) para siempre"})
    return "Pendiente: el usuario debe confirmar el borrado del mapa con el botón. Se borra definitivamente."


HERRAMIENTAS = (crear_mapa, estado_mapas, listar_mapas, borrar_mapa)
