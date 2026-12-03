"""Agenda y pacientes de LuzIA (Aevum Wellness).

Las citas viven en la web (Flask/Postgres de Render) y se leen por su API de administración:
    LUZIA_WEB_URL=https://tu-sitio.onrender.com     LUZIA_WEB_TOKEN=<ADMIN_TOKEN de la web>
Pacientes, preferencias, seguimientos, evoluciones y pagos se guardan en SQLite local (LUZIA_DB).
WhatsApp a pacientes: nunca sale solo; la dueña confirma el lote con un botón Sí/No.
"""
import difflib
import os
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import json
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import perfiles
import whatsapp

try:
    import adb_seguro
    _log = adb_seguro.log
except Exception:
    def _log(m):
        print(m, flush=True)

WEB = os.environ.get("LUZIA_WEB_URL", "").rstrip("/")
TOKEN = os.environ.get("LUZIA_WEB_TOKEN", "").strip()
TZ = ZoneInfo(os.environ.get("LUZIA_TZ", "America/Lima"))
PAIS = re.sub(r"\D", "", os.environ.get("LUZIA_WA_PAIS", "51"))
DB = Path(os.environ.get("LUZIA_DB", Path.home() / "luzia_datos" / "luzia.db"))
DIAS_EVOLUCION = int(os.environ.get("LUZIA_DIAS_EVOLUCION", "14"))
NEGOCIO = os.environ.get("LUZIA_NEGOCIO", "Aevum Wellness")
DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")

REGLAS = (
    "AGENDA: para citas, pacientes, pagos y seguimientos usa SIEMPRE las herramientas de agenda; nunca inventes citas, "
    "nombres ni montos. Los mensajes a pacientes los prepara la herramienta y la dueña los confirma con un botón: "
    "no digas que se enviaron hasta que ella confirme. Responde corto, con horas como se dicen ('las tres y media'). "
    "Si falta un dato (paciente, monto) pregúntalo, una sola cosa a la vez. Los montos son en soles. "
)

_lock = threading.Lock()
pendientes = {}
_nuevos = []


# ---------- utilidades ----------
def _sin(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn").strip()


def _hoy():
    return datetime.now(TZ).date()


def _db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE IF NOT EXISTS pacientes(id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, tel TEXT UNIQUE,
        canal TEXT DEFAULT '', horario TEXT DEFAULT '', creado TEXT);
    CREATE TABLE IF NOT EXISTS seguimientos(id INTEGER PRIMARY KEY, paciente_id INTEGER, texto TEXT, creado TEXT, hecho INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS evoluciones(id INTEGER PRIMARY KEY, paciente_id INTEGER, fecha TEXT, nota TEXT);
    CREATE TABLE IF NOT EXISTS pagos(id INTEGER PRIMARY KEY, paciente_id INTEGER, monto REAL, metodo TEXT, concepto TEXT, fecha TEXT);
    """)
    return c


def _digitos(t):
    return re.sub(r"\D", "", t or "")


def _numero_wa(tel):
    n = _digitos(tel)
    if len(n) == 9 and PAIS:  # móvil peruano sin código de país
        n = PAIS + n
    return n if 10 <= len(n) <= 15 else ""


def _api(ruta, params=None, metodo="GET", cuerpo=None):
    if not WEB or not TOKEN:
        raise RuntimeError("falta configurar LUZIA_WEB_URL y LUZIA_WEB_TOKEN")
    url = WEB + ruta + (("?" + urllib.parse.urlencode(params)) if params else "")
    req = urllib.request.Request(url, method=metodo, headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"},
                                 data=json.dumps(cuerpo).encode() if cuerpo is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"la web respondió {e.code}")
    except urllib.error.URLError:
        raise RuntimeError("no hay conexión con la web de reservas")


def _citas(desde, hasta=None):
    p = {"desde": desde.isoformat()}
    if hasta:
        p["hasta"] = hasta.isoformat()
    return _api("/api/admin/reservas", p)


def _fecha(txt):
    t = _sin(txt) or "hoy"
    hoy = _hoy()
    if t in ("hoy", ""):
        return hoy
    if t == "manana":
        return hoy + timedelta(days=1)
    if t in ("pasado manana", "pasadomanana"):
        return hoy + timedelta(days=2)
    if t == "ayer":
        return hoy - timedelta(days=1)
    for i, d in enumerate(DIAS):
        if t == _sin(d):
            return hoy + timedelta(days=(i - hoy.weekday()) % 7 or 7)
    try:
        return date.fromisoformat(t)
    except ValueError:
        raise ValueError(f"no entendí la fecha «{txt}»; usa hoy, mañana, un día de la semana o AAAA-MM-DD")


def _periodo(txt):
    t = _sin(txt) or "semana"
    hoy = _hoy()
    if t in ("hoy", "dia"):
        return hoy, hoy
    if t in ("ayer",):
        return hoy - timedelta(days=1), hoy - timedelta(days=1)
    if t in ("semana", "esta semana"):
        ini = hoy - timedelta(days=hoy.weekday())
        return ini, ini + timedelta(days=6)
    if t in ("mes", "este mes"):
        ini = hoy.replace(day=1)
        fin = (ini + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        return ini, fin
    if t in ("siempre", "todo", "historico", "año", "ano"):
        return date(2024, 1, 1), hoy + timedelta(days=365)
    f = _fecha(t)
    return f, f


def _hora_hablada(h):
    hh, mm = (int(x) for x in h.split(":"))
    return f"{hh}:{mm:02d}"


def _upsert_paciente(c, nombre, tel):
    d = _digitos(tel)
    r = c.execute("SELECT * FROM pacientes WHERE tel=?", (d,)).fetchone()
    if r:
        return r
    c.execute("INSERT INTO pacientes(nombre,tel,creado) VALUES(?,?,?)", (nombre.strip().title(), d, datetime.now(TZ).isoformat(timespec="seconds")))
    return c.execute("SELECT * FROM pacientes WHERE tel=?", (d,)).fetchone()


def _sincronizar(c):
    """Crea la ficha de cada persona que haya reservado (por teléfono)."""
    try:
        for r in _citas(date(2024, 1, 1)):
            _upsert_paciente(c, r["nombre"], r["tel"])
        c.commit()
    except RuntimeError:
        pass


def _paciente(c, nombre):
    _sincronizar(c)
    k = _sin(nombre)
    if not k:
        raise ValueError("falta el nombre del paciente")
    filas = c.execute("SELECT * FROM pacientes").fetchall()
    exactos = [f for f in filas if _sin(f["nombre"]) == k]
    if len(exactos) == 1:
        return exactos[0]
    parciales = [f for f in filas if k in _sin(f["nombre"]) or any(p == k for p in _sin(f["nombre"]).split())]
    if len(parciales) == 1:
        return parciales[0]
    if len(parciales) > 1:
        raise ValueError("hay varias pacientes parecidas: " + ", ".join(f["nombre"] for f in parciales[:4]) + ". ¿Cuál?")
    cerca = difflib.get_close_matches(k, [_sin(f["nombre"]) for f in filas], n=1, cutoff=0.7)
    if cerca:
        return next(f for f in filas if _sin(f["nombre"]) == cerca[0])
    raise ValueError(f"no encuentro a «{nombre}»")


def _guard(fn):
    def w(*a, **k):
        try:
            return fn(*a, **k)
        except (ValueError, RuntimeError) as e:
            return f"Error: {e}"
    w.__name__, w.__doc__ = fn.__name__, fn.__doc__
    return w


# ---------- lotes de WhatsApp con confirmación ----------
def _preparar_lote(titulo, mensajes):
    """mensajes: lista de (nombre, tel, texto). Queda pendiente hasta que la dueña toque Sí."""
    validos = [(n, _numero_wa(t), x) for n, t, x in mensajes if _numero_wa(t)]
    sin_num = len(mensajes) - len(validos)
    if not validos:
        return "No hay nadie a quien escribirle (sin teléfono válido)."
    id = uuid.uuid4().hex[:8]
    with _lock:
        pendientes[id] = {"titulo": titulo, "lista": validos, "t": time.time()}
        _nuevos.append(id)
    extra = f" ({sin_num} sin teléfono válido)" if sin_num else ""
    return (f"Preparé {len(validos)} mensajes de {titulo}{extra}. En la pantalla le aparece el botón Sí/No; "
            "no se envían hasta que confirme. No repitas la acción.")


def tomar_nuevos():
    with _lock:
        ids, _nuevos[:] = list(_nuevos), []
        return [{"id": i, "tipo": "adb",
                 "texto": f"¿Enviar {len(pendientes[i]['lista'])} WhatsApp de {pendientes[i]['titulo']}? "
                          + "; ".join(n for n, _, _ in pendientes[i]["lista"][:6])}
                for i in ids if i in pendientes]


def confirmar(id, ok):
    with _lock:
        p = pendientes.pop(id, None)
    if not p:
        return "Esa confirmación ya no existe."
    if not ok:
        return "Cancelado, no envié nada."
    enviados, fallos = 0, []
    for nombre, num, texto in p["lista"]:
        try:
            r = whatsapp._enviar(num, texto)
        except Exception as e:
            _log(f"AGENDA WA error {nombre}: {type(e).__name__}: {e}")
            r = False
        if r is None:
            return "No hay WhatsApp conectado (falta JARVIS_WA_URL). No envié nada."
        if r:
            enviados += 1
        else:
            fallos.append(nombre)
        time.sleep(1.5)  # ritmo humano: evita que Meta/WhatsApp marque el número
    _log(f"AGENDA WA lote {p['titulo']}: {enviados} enviados, {len(fallos)} fallos")
    return f"Enviados {enviados}." + (f" Fallaron: {', '.join(fallos)}." if fallos else "")


# ---------- 1. citas del día y confirmación ----------
@_guard
def citas_del_dia(fecha: str = "hoy") -> str:
    """Lista las citas de un día con hora, paciente, tratamiento y estado.

    Args:
        fecha: "hoy", "mañana", un día de la semana o AAAA-MM-DD.
    """
    f = _fecha(fecha)
    cs = [c for c in _citas(f, f) if c["estado"] != "cancelada"]
    if not cs:
        return f"No hay citas el {DIAS[f.weekday()]} {f.day}."
    return f"{len(cs)} citas el {DIAS[f.weekday()]} {f.day}: " + "; ".join(
        f"{_hora_hablada(c['hora'])} {c['nombre']}, {c['serv']} ({c['estado']})" for c in cs)


@_guard
def confirmar_citas_del_dia(fecha: str = "hoy") -> str:
    """Prepara el WhatsApp para pedir a cada paciente del día que confirme su asistencia (la dueña aprueba el envío).

    Args:
        fecha: "hoy" o "mañana".
    """
    f = _fecha(fecha)
    cs = [c for c in _citas(f, f) if c["estado"] == "pendiente"]
    if not cs:
        return "No hay citas pendientes de confirmar ese día."
    return _preparar_lote("confirmación", [
        (c["nombre"], c["tel"],
         f"Hola {c['nombre'].split()[0]}, te escribimos de {NEGOCIO}. ¿Confirmas tu cita de {c['serv']} "
         f"el {DIAS[f.weekday()]} {f.day} a las {_hora_hablada(c['hora'])}? Responde SÍ para confirmar o NO para reprogramar.")
        for c in cs])


@_guard
def marcar_cita(paciente: str, estado: str, fecha: str = "hoy") -> str:
    """Cambia el estado de la cita de un paciente (cuando responde que sí viene o que cancela).

    Args:
        paciente: Nombre del paciente.
        estado: "confirmada", "cancelada" o "pendiente".
        fecha: Día de la cita: "hoy", "mañana" o AAAA-MM-DD.
    """
    estado = _sin(estado)
    estado = {"confirmar": "confirmada", "cancelar": "cancelada"}.get(estado, estado)
    if estado not in ("confirmada", "cancelada", "pendiente"):
        return "Error: el estado debe ser confirmada, cancelada o pendiente."
    f = _fecha(fecha)
    k = _sin(paciente)
    cs = [c for c in _citas(f, f) if c["estado"] != "cancelada" and k and k in _sin(c["nombre"])]
    if not cs:
        return f"No encuentro una cita activa de «{paciente}» ese día."
    if len(cs) > 1:
        return "Hay varias: " + ", ".join(f"{c['nombre']} {_hora_hablada(c['hora'])}" for c in cs) + ". ¿Cuál?"
    _api("/api/admin/reservas/" + cs[0]["code"], metodo="PATCH", cuerpo={"estado": estado})
    return f"Cita de {cs[0]['nombre']} a las {_hora_hablada(cs[0]['hora'])}: {estado}."


# ---------- 2. recordatorios ----------
@_guard
def enviar_recordatorios(fecha: str = "mañana") -> str:
    """Prepara el recordatorio por WhatsApp para los pacientes con cita ese día (la dueña aprueba el envío).
    Respeta a quienes pidieron que no se les escriba por WhatsApp.

    Args:
        fecha: "mañana" (lo habitual), "hoy" o AAAA-MM-DD.
    """
    f = _fecha(fecha)
    c = _db()
    msgs, omitidos = [], []
    for r in _citas(f, f):
        if r["estado"] == "cancelada":
            continue
        pac = _upsert_paciente(c, r["nombre"], r["tel"])
        if pac["canal"] == "llamada":
            omitidos.append(r["nombre"])
            continue
        msgs.append((r["nombre"], r["tel"],
                     f"Hola {r['nombre'].split()[0]}, te recordamos tu cita de {r['serv']} en {NEGOCIO} "
                     f"el {DIAS[f.weekday()]} {f.day} a las {_hora_hablada(r['hora'])}. ¡Te esperamos!"))
    c.commit()
    if not msgs and not omitidos:
        return "No hay citas ese día."
    out = _preparar_lote("recordatorio", msgs) if msgs else "No hay a quién escribirle por WhatsApp."
    if omitidos:
        out += " Prefieren llamada: " + ", ".join(omitidos) + "."
    return out


# ---------- 3. espacios libres ----------
def _rangos(horas):
    if not horas:
        return ""
    paso = lambda h: int(h.split(":")[0]) * 60 + int(h.split(":")[1])
    grupos, ini, ant = [], horas[0], horas[0]
    for h in horas[1:]:
        if paso(h) - paso(ant) == 30:
            ant = h
            continue
        grupos.append((ini, ant))
        ini = ant = h
    grupos.append((ini, ant))
    return ", ".join(a if a == b else f"{a} a {b}" for a, b in grupos)


@_guard
def espacios_libres(dias: int = 7, desde: str = "hoy") -> str:
    """Dice qué horarios libres hay en la agenda de los próximos días.

    Args:
        dias: Cuántos días mirar (por defecto 7).
        desde: Primer día: "hoy", "mañana" o AAAA-MM-DD.
    """
    ini = _fecha(desde)
    ahora = datetime.now(TZ)
    out = []
    for i in range(max(1, min(int(dias), 14))):
        f = ini + timedelta(days=i)
        r = _api("/api/disponibilidad", {"fecha": f.isoformat()})
        libres = r.get("libres", [])
        if f == ahora.date():
            libres = [h for h in libres if int(h.split(":")[0]) * 60 + int(h.split(":")[1]) > ahora.hour * 60 + ahora.minute]
            if not libres:
                continue
        if libres:
            out.append(f"{DIAS[f.weekday()]} {f.day}: {_rangos(libres)}")
        elif f.weekday() != 6:
            out.append(f"{DIAS[f.weekday()]} {f.day}: lleno")
    return "Libres. " + "; ".join(out) if out else "No hay espacios libres en ese rango."


# ---------- 4. preferencia de contacto ----------
@_guard
def preferencia_contacto(paciente: str, canal: str, horario: str = "") -> str:
    """Guarda si el paciente quiere que lo llamen o le escriban por WhatsApp, y a qué hora.

    Args:
        paciente: Nombre del paciente.
        canal: "llamada" o "whatsapp".
        horario: Horario preferido, por ejemplo "después de las 6 pm" (opcional).
    """
    k = _sin(canal)
    canal = "llamada" if k.startswith(("llam", "tel")) else "whatsapp" if "whats" in k or k == "wsp" else ""
    if not canal:
        return "Error: el canal debe ser llamada o whatsapp."
    c = _db()
    p = _paciente(c, paciente)
    c.execute("UPDATE pacientes SET canal=?, horario=? WHERE id=?", (canal, horario.strip(), p["id"]))
    c.commit()
    return f"{p['nombre']}: prefiere {canal}" + (f", {horario.strip()}." if horario.strip() else ".")


# ---------- 6. seguimientos ----------
@_guard
def anotar_seguimiento(paciente: str, texto: str) -> str:
    """Anota qué hay que hacer con el paciente en su próxima consulta.

    Args:
        paciente: Nombre del paciente.
        texto: Qué seguimiento hacer, por ejemplo "medir abdomen y revisar la dieta".
    """
    if not texto.strip():
        return "Error: falta qué anotar."
    c = _db()
    p = _paciente(c, paciente)
    c.execute("INSERT INTO seguimientos(paciente_id,texto,creado) VALUES(?,?,?)", (p["id"], texto.strip(), datetime.now(TZ).isoformat(timespec="seconds")))
    c.commit()
    return f"Anotado para la próxima consulta de {p['nombre']}."


@_guard
def ver_seguimientos(paciente: str = "") -> str:
    """Dice los seguimientos pendientes de un paciente, o de todos si no se indica.

    Args:
        paciente: Nombre del paciente (vacío = todos).
    """
    c = _db()
    if paciente.strip():
        p = _paciente(c, paciente)
        rows = c.execute("SELECT s.id,s.texto,? AS nombre FROM seguimientos s WHERE paciente_id=? AND hecho=0", (p["nombre"], p["id"])).fetchall()
    else:
        rows = c.execute("SELECT s.id,s.texto,p.nombre FROM seguimientos s JOIN pacientes p ON p.id=s.paciente_id WHERE hecho=0").fetchall()
    return "; ".join(f"{r['nombre']}: {r['texto']}" for r in rows) or "No hay seguimientos pendientes."


@_guard
def cerrar_seguimiento(paciente: str) -> str:
    """Marca como hechos los seguimientos pendientes de un paciente.

    Args:
        paciente: Nombre del paciente.
    """
    c = _db()
    p = _paciente(c, paciente)
    n = c.execute("UPDATE seguimientos SET hecho=1 WHERE paciente_id=? AND hecho=0", (p["id"],)).rowcount
    c.commit()
    return f"Cerré {n} seguimiento(s) de {p['nombre']}."


# ---------- 7. ficha ----------
@_guard
def abrir_ficha(paciente: str) -> str:
    """Abre la ficha de un paciente: contacto, preferencia, historial de citas, seguimientos, evolución y pagos.

    Args:
        paciente: Nombre del paciente.
    """
    c = _db()
    p = _paciente(c, paciente)
    cs = [r for r in _citas(date(2024, 1, 1)) if _digitos(r["tel"]) == p["tel"] and r["estado"] != "cancelada"]
    hoy = _hoy().isoformat()
    pasadas = [r for r in cs if r["fecha"] < hoy]
    prox = next((r for r in cs if r["fecha"] >= hoy), None)
    seg = [r["texto"] for r in c.execute("SELECT texto FROM seguimientos WHERE paciente_id=? AND hecho=0", (p["id"],))]
    ev = c.execute("SELECT fecha,nota FROM evoluciones WHERE paciente_id=? ORDER BY fecha DESC LIMIT 1", (p["id"],)).fetchone()
    pagos = c.execute("SELECT COALESCE(SUM(monto),0) t, COUNT(*) n FROM pagos WHERE paciente_id=?", (p["id"],)).fetchone()
    partes = [f"{p['nombre']}, teléfono {p['tel']}"]
    partes.append(f"prefiere {p['canal']}" + (f" {p['horario']}" if p["horario"] else "") if p["canal"] else "sin preferencia de contacto")
    partes.append(f"{len(pasadas)} citas pasadas" + (f", la última {pasadas[-1]['serv']} el {pasadas[-1]['fecha']}" if pasadas else ""))
    partes.append(f"próxima: {prox['serv']} el {prox['fecha']} a las {_hora_hablada(prox['hora'])}" if prox else "sin próxima cita")
    partes.append("seguimientos: " + "; ".join(seg) if seg else "sin seguimientos pendientes")
    partes.append(f"última evolución ({ev['fecha']}): {ev['nota']}" if ev else "sin evolución registrada")
    partes.append(f"pagos: {pagos['n']}, total S/ {pagos['t']:.0f}")
    return ". ".join(partes) + "."


# ---------- 8. evolución ----------
@_guard
def anotar_evolucion(paciente: str, nota: str) -> str:
    """Registra la evolución del paciente hoy (medidas, avance, observaciones).

    Args:
        paciente: Nombre del paciente.
        nota: Cómo va, por ejemplo "bajó 2 cm de abdomen".
    """
    if not nota.strip():
        return "Error: falta la nota."
    c = _db()
    p = _paciente(c, paciente)
    c.execute("INSERT INTO evoluciones(paciente_id,fecha,nota) VALUES(?,?,?)", (p["id"], _hoy().isoformat(), nota.strip()))
    c.commit()
    return f"Evolución de {p['nombre']} registrada."


@_guard
def recordar_evoluciones(fecha: str = "hoy") -> str:
    """Dice de qué pacientes con cita ese día toca registrar la evolución (sin registro en los últimos días).

    Args:
        fecha: "hoy" o "mañana".
    """
    f = _fecha(fecha)
    c = _db()
    toca = []
    for r in _citas(f, f):
        if r["estado"] == "cancelada":
            continue
        p = _upsert_paciente(c, r["nombre"], r["tel"])
        ult = c.execute("SELECT MAX(fecha) m FROM evoluciones WHERE paciente_id=?", (p["id"],)).fetchone()["m"]
        if not ult or (f - date.fromisoformat(ult)).days >= DIAS_EVOLUCION:
            toca.append(f"{r['nombre']} ({'sin registro' if not ult else 'última ' + ult})")
    c.commit()
    return "Toca registrar evolución de: " + "; ".join(toca) + "." if toca else "Nadie necesita registro de evolución ese día."


# ---------- 9, 11, 12. conteos y resúmenes ----------
@_guard
def conteo_citas(fecha: str = "hoy") -> str:
    """Cuenta las citas de un día por estado.

    Args:
        fecha: "hoy", "ayer", "mañana" o AAAA-MM-DD.
    """
    f = _fecha(fecha)
    cn = Counter(c["estado"] for c in _citas(f, f))
    activas = cn["confirmada"] + cn["pendiente"]
    return (f"{DIAS[f.weekday()]} {f.day}: {activas} citas ({cn['confirmada']} confirmadas, {cn['pendiente']} pendientes) "
            f"y {cn['cancelada']} canceladas.")


@_guard
def citas_canceladas(periodo: str = "semana") -> str:
    """Resume las citas canceladas de un periodo.

    Args:
        periodo: "hoy", "semana", "mes" o una fecha.
    """
    a, b = _periodo(periodo)
    cs = [c for c in _citas(a, b) if c["estado"] == "cancelada"]
    if not cs:
        return "No hay citas canceladas en ese periodo."
    top = Counter(c["serv"] for c in cs).most_common(2)
    return (f"{len(cs)} canceladas. Más canceladas: " + ", ".join(f"{s} ({n})" for s, n in top) + ". "
            + "; ".join(f"{c['nombre']} {c['fecha'][5:]} {_hora_hablada(c['hora'])}" for c in cs[:6]))


@_guard
def tratamiento_mas_agendado(periodo: str = "mes") -> str:
    """Dice qué tratamiento se agenda más (sin contar canceladas).

    Args:
        periodo: "semana", "mes" o "siempre".
    """
    a, b = _periodo(periodo)
    cs = [c for c in _citas(a, b) if c["estado"] != "cancelada" and c["serv"] != "Valoración corporal"]
    if not cs:
        return "No hay citas en ese periodo."
    top = Counter(c["serv"] for c in cs).most_common(3)
    return "Más agendados: " + ", ".join(f"{s} ({n})" for s, n in top) + "."


# ---------- 10. pagos ----------
@_guard
def registrar_pago(paciente: str, monto: float, metodo: str = "efectivo", concepto: str = "") -> str:
    """Registra un pago de un paciente.

    Args:
        paciente: Nombre del paciente.
        monto: Monto en soles.
        metodo: "efectivo", "yape", "plin", "tarjeta" o "transferencia".
        concepto: Tratamiento o paquete que se pagó (opcional).
    """
    monto = float(monto)
    if monto <= 0:
        return "Error: el monto debe ser mayor que cero."
    c = _db()
    p = _paciente(c, paciente)
    c.execute("INSERT INTO pagos(paciente_id,monto,metodo,concepto,fecha) VALUES(?,?,?,?,?)",
              (p["id"], monto, _sin(metodo) or "efectivo", concepto.strip(), _hoy().isoformat()))
    c.commit()
    hoy = c.execute("SELECT COALESCE(SUM(monto),0) t FROM pagos WHERE fecha=?", (_hoy().isoformat(),)).fetchone()["t"]
    return f"Pago de S/ {monto:.0f} de {p['nombre']} registrado ({_sin(metodo) or 'efectivo'}). Hoy van S/ {hoy:.0f}."


@_guard
def resumen_pagos(periodo: str = "hoy") -> str:
    """Suma los pagos registrados de un periodo, por método.

    Args:
        periodo: "hoy", "semana" o "mes".
    """
    a, b = _periodo(periodo)
    c = _db()
    rows = c.execute("SELECT metodo, SUM(monto) t, COUNT(*) n FROM pagos WHERE fecha BETWEEN ? AND ? GROUP BY metodo",
                     (a.isoformat(), b.isoformat())).fetchall()
    if not rows:
        return "No hay pagos registrados en ese periodo."
    return f"Total S/ {sum(r['t'] for r in rows):.0f}: " + ", ".join(f"{r['metodo']} S/ {r['t']:.0f}" for r in rows) + "."


# ---------- 5. temporizador ----------
@_guard
def poner_temporizador(minutos: float, etiqueta: str = "") -> str:
    """Pone un temporizador que avisa al terminar.

    Args:
        minutos: Duración en minutos (admite decimales, por ejemplo 0.5).
        etiqueta: Para qué es, por ejemplo "radiofrecuencia" (opcional).
    """
    import alarmas
    m = float(minutos)
    if not 0 < m <= 600:
        return "Error: la duración debe estar entre unos segundos y 10 horas."
    pid = perfiles.actual()["id"]
    ts = time.time() + m * 60
    et = etiqueta.strip() or "Temporizador"
    alarmas.crear(pid, ts, et, f"Terminó el temporizador: {et}.", f"Terminó el temporizador de {et}.")
    return f"Temporizador de {m:g} min{' para ' + etiqueta.strip() if etiqueta.strip() else ''} puesto."


# ---------- atajos sin modelo (rápidos) ----------
_AT = (
    (re.compile(r"\b(cu[aá]ntas|cuantas|conteo|cuenta)\b.*\bcitas\b"), lambda t: conteo_citas("ayer" if "ayer" in t else "mañana" if "ma" in t and "ana" in t else "hoy")),
    (re.compile(r"\b(citas|agenda)\b.*\b(hoy|de hoy)\b|\bqu[eé] citas (tengo|hay)\b"), lambda t: citas_del_dia("mañana" if "mañana" in t or "manana" in t else "hoy")),
    (re.compile(r"\b(espacios|huecos|horarios|horas)\b.*\b(libres?|disponibles?)\b|\bqu[eé] (espacios|huecos) (tengo|hay)\b"), lambda t: espacios_libres(7)),
    (re.compile(r"\bcanceladas?\b"), lambda t: citas_canceladas("mes" if "mes" in t else "semana")),
    (re.compile(r"\btratamiento\b.*\bm[aá]s\b|\bm[aá]s agendad"), lambda t: tratamiento_mas_agendado("semana" if "semana" in t else "mes")),
)


def atajo(texto):
    t = _sin(texto)
    if not t:
        return None
    for rx, fn in _AT:
        if rx.search(t):
            return fn(t)
    return None


HERRAMIENTAS = (citas_del_dia, confirmar_citas_del_dia, marcar_cita, enviar_recordatorios, espacios_libres,
                preferencia_contacto, anotar_seguimiento, ver_seguimientos, cerrar_seguimiento, abrir_ficha,
                anotar_evolucion, recordar_evoluciones, conteo_citas, citas_canceladas, tratamiento_mas_agendado,
                registrar_pago, resumen_pagos, poner_temporizador)
