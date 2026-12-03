"""Herramientas de Jarvis para ordenar fotos y videos por fecha.

Seguridad:
- Nunca borra nada y nunca sobrescribe: si un nombre ya existe, agrega _2, _3...
- Solo trabaja dentro de las raíces permitidas (jarvis.PERMITIDAS).
- Ordenar es en dos pasos: primero se prepara un plan (no mueve nada) y recién
  se mueve cuando el usuario lo aprueba. Cada orden se guarda en _ordenes/ y se
  puede deshacer.
"""
import json
import re
import shutil
import time
import uuid
from collections import Counter
from datetime import datetime

import jarvis

EXT = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif", ".mp4", ".mov", ".3gp", ".avi", ".mkv"}
ORDENES = jarvis.BASE / "_ordenes"
IGNORAR = {"_papelera", "_ordenes"}
REGLAS = (
    "Para ordenar fotos: primero usa resumen_fotos si hace falta, luego ordenar_fotos, que "
    "solo prepara un plan sin mover nada. Cuéntale al usuario el plan y espera a que diga "
    "que sí con claridad. Solo entonces llama a aplicar_orden. Nunca la llames antes. "
)

_FECHA_NOMBRE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")


def _rel(p):
    """Ruta relativa a BASE; si queda fuera (celular/pc), se deja absoluta."""
    try:
        return p.relative_to(jarvis.BASE)
    except ValueError:
        return p


def _fecha(p):
    """Devuelve (año, mes, de_dónde_salió): nombre del archivo, EXIF o fecha de modificación."""
    m = _FECHA_NOMBRE.search(p.name)
    if m and 1990 <= int(m.group(1)) <= datetime.now().year + 1:
        return m.group(1), m.group(2), "nombre"
    try:
        from PIL import Image  # opcional

        with Image.open(p) as im:
            raw = (im.getexif().get_ifd(0x8769) or {}).get(36867) or im.getexif().get(306)
        if raw and re.match(r"\d{4}:\d{2}:\d{2}", str(raw)):
            return str(raw)[:4], str(raw)[5:7], "EXIF"
    except Exception:
        pass
    t = time.localtime(p.stat().st_mtime)
    return f"{t.tm_year:04d}", f"{t.tm_mon:02d}", "fecha del archivo"


def _archivos(carpeta, excluir=None):
    for p in sorted(carpeta.rglob("*")):
        rel = _rel(p)
        if rel.parts[0] in IGNORAR or (excluir and (p == excluir or excluir in p.parents)):
            continue
        if p.is_file() and p.suffix.lower() in EXT:
            yield p


def resumen_fotos(ruta: str = ".") -> str:
    """Cuenta las fotos y videos de una carpeta y dice de qué años son. No mueve nada.

    Args:
        ruta: Ruta relativa de la carpeta a revisar. Usa "." para todo el espacio de trabajo.
    """
    carpeta = jarvis._seguro(ruta)
    if not carpeta.is_dir():
        return f"No existe la carpeta: {ruta}"
    por_anio, fuentes, total = Counter(), Counter(), 0
    for p in _archivos(carpeta):
        a, _, f = _fecha(p)
        por_anio[a] += 1
        fuentes[f] += 1
        total += 1
    if not total:
        return "No encontré fotos ni videos en esa carpeta."
    anios = ", ".join(f"{a}: {n}" for a, n in sorted(por_anio.items()))
    orig = ", ".join(f"{n} por {f}" for f, n in fuentes.most_common())
    return f"{total} archivos. Por año -> {anios}. Fecha tomada de: {orig}."


def ordenar_fotos(origen: str, destino: str = "Fotos_ordenadas") -> str:
    """Prepara un plan para mover las fotos y videos de una carpeta a destino/AÑO/MES. NO mueve nada todavía.

    Args:
        origen: Ruta relativa de la carpeta con las fotos a ordenar.
        destino: Ruta relativa de la carpeta donde quedarán ordenadas por año y mes.
    """
    src, dst = jarvis._seguro(origen), jarvis._seguro(destino)
    if not src.is_dir():
        return f"No existe la carpeta: {origen}"
    usados, movs, meses = set(), [], Counter()
    for p in _archivos(src, excluir=dst):
        a, m, _ = _fecha(p)
        carpeta = dst / a / m
        nuevo, n = carpeta / p.name, 1
        while nuevo.exists() or nuevo in usados:
            n += 1
            nuevo = carpeta / f"{p.stem}_{n}{p.suffix}"
        usados.add(nuevo)
        if nuevo != p:
            movs.append([str(_rel(p)), str(_rel(nuevo))])
            meses[f"{a}/{m}"] += 1
    if not movs:
        return "No hay nada que mover: no encontré fotos o ya están ordenadas."
    ORDENES.mkdir(exist_ok=True)
    id = uuid.uuid4().hex[:8]
    (ORDENES / f"{id}.json").write_text(
        json.dumps({"estado": "pendiente", "movs": movs}, ensure_ascii=False), encoding="utf-8")
    top = ", ".join(f"{k}: {v}" for k, v in sorted(meses.items())[:12])
    mas = f" (y {len(meses) - 12} meses más)" if len(meses) > 12 else ""
    return (f"Plan {id}: se moverían {len(movs)} archivos a '{destino}'. Por mes -> {top}{mas}. "
            f"Ejemplo: {movs[0][0]} -> {movs[0][1]}. Todavía no se movió nada. "
            f"Necesito que el usuario confirme para llamar a aplicar_orden con el id {id}.")


def aplicar_orden(id: str) -> str:
    """Ejecuta un plan de ordenar_fotos ya aprobado por el usuario. Solo llamarla tras su confirmación.

    Args:
        id: Identificador del plan, el que devolvió ordenar_fotos.
    """
    f = ORDENES / f"{re.sub(r'[^0-9a-f]', '', id)}.json"
    if not f.is_file():
        return "Ese plan no existe."
    d = json.loads(f.read_text(encoding="utf-8"))
    if d["estado"] != "pendiente":
        return f"Ese plan ya está {d['estado']}."
    hechos = []
    for a, b in d["movs"]:
        o, n = jarvis._seguro(a), jarvis._seguro(b)
        if o.is_file() and not n.exists():
            n.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(o), str(n))
            hechos.append([a, b])
    d["estado"], d["movs"] = "aplicado", hechos
    f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return f"Listo: moví {len(hechos)} archivos. Se puede deshacer con deshacer_orden({id})."


def deshacer_orden(id: str) -> str:
    """Devuelve los archivos de una orden ya aplicada a su lugar original.

    Args:
        id: Identificador de la orden aplicada.
    """
    f = ORDENES / f"{re.sub(r'[^0-9a-f]', '', id)}.json"
    if not f.is_file():
        return "Esa orden no existe."
    d = json.loads(f.read_text(encoding="utf-8"))
    if d["estado"] != "aplicado":
        return f"Esa orden está {d['estado']}, no hay nada que deshacer."
    vueltos = 0
    for a, b in d["movs"]:
        o, n = jarvis._seguro(a), jarvis._seguro(b)
        if n.is_file() and not o.exists():
            o.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(n), str(o))
            vueltos += 1
    d["estado"] = "deshecho"
    f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return f"Deshecho: devolví {vueltos} archivos a su lugar."
