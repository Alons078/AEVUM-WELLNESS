"""Aevum Wellness - servidor de reservas (Flask + base de datos).

Sirve el sitio (carpeta site/) y la API:
  POST  /api/reservas              crea una reserva y devuelve el código
  GET   /api/reservas/<código>     seguimiento público: solo servicio, fecha, hora y estado
  GET   /api/disponibilidad?fecha= horas ocupadas de un día
  GET   /api/admin/reservas        (token) lista completa; ?desde=&hasta= (AAAA-MM-DD) para pasadas o rangos
  PATCH /api/admin/reservas/<cod>  (token) cambia el estado
"""
import os, re, secrets, threading, time
from collections import defaultdict, deque
from datetime import datetime, date
from zoneinfo import ZoneInfo

from flask import Flask, jsonify, request, send_from_directory, Response
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

BASE = os.path.dirname(os.path.abspath(__file__))
TZ = ZoneInfo(os.environ.get("TZ_NEGOCIO", "America/Lima"))
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
WA_NUMBER = re.sub(r"\D", "", os.environ.get("WA_NUMBER", ""))

SERVICIOS = {
    "valoracion": "Valoración corporal",
    "masaje-relajante": "Masaje relajante",
    "masaje-descontracturante": "Masaje descontracturante",
    "drenaje-linfatico": "Drenaje linfático",
    "ritual-cuencos": "Ritual con cuencos",
    "cavitacion": "Cavitación",
    "radiofrecuencia": "Radiofrecuencia",
    "laser-corporal": "Láser corporal",
    "maderoterapia": "Maderoterapia",
    "electroestimulacion": "Electroestimulación",
    "programa-moldeado": "Programa de moldeado",
}
ESTADOS = ("pendiente", "confirmada", "cancelada")
ALPHA = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"  # sin 0, O, 1, I, L
CODE_RE = re.compile(r"^AE-[A-Z0-9]{4}-[A-Z0-9]{4}$")

db_url = os.environ.get("DATABASE_URL", "sqlite:///" + os.path.join(BASE, "ae.db"))
if db_url.startswith("postgres://"):
    db_url = "postgresql+psycopg2://" + db_url[len("postgres://"):]
elif db_url.startswith("postgresql://"):
    db_url = "postgresql+psycopg2://" + db_url[len("postgresql://"):]
engine = create_engine(db_url, pool_pre_ping=True)

with engine.begin() as c:
    c.execute(text("""
        CREATE TABLE IF NOT EXISTS reservas (
            code TEXT PRIMARY KEY,
            nombre TEXT NOT NULL,
            tel TEXT NOT NULL,
            slug TEXT NOT NULL,
            serv TEXT NOT NULL,
            fecha TEXT NOT NULL,
            hora TEXT NOT NULL,
            nota TEXT NOT NULL DEFAULT '',
            estado TEXT NOT NULL DEFAULT 'pendiente',
            creada TEXT NOT NULL
        )"""))
    # una cabina: no se puede reservar dos veces el mismo día y hora (salvo canceladas)
    c.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_slot ON reservas (fecha, hora) WHERE estado <> 'cancelada'"))

app = Flask(__name__, static_folder=os.path.join(BASE, "site"), static_url_path="")

# ---------- utilidades ----------
_hits = defaultdict(deque)
_lock = threading.Lock()

def client_ip():
    xff = request.headers.get("X-Forwarded-For", "")
    return (xff.split(",")[0].strip() or request.remote_addr or "?")

def limited(key, n, window):
    now = time.time()
    k = (client_ip(), key)
    with _lock:
        q = _hits[k]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= n:
            return True
        q.append(now)
    return False

def slots(fecha):
    d = date.fromisoformat(fecha)
    dow = (d.weekday() + 1) % 7  # 0 = domingo
    if dow == 0:
        return []
    last = 14 if dow == 6 else 18
    out = []
    for h in range(9, last + 1):
        for m in ("00", "30"):
            if h == last and m == "30":
                continue
            out.append(f"{h}:{m}")
    return out

def new_code():
    s = "".join(secrets.choice(ALPHA) for _ in range(8))
    return f"AE-{s[:4]}-{s[4:]}"

def norm_code(raw):
    s = re.sub(r"[^A-Z0-9]", "", str(raw or "").upper())
    if s.startswith("AE"):
        s = s[2:]
    return f"AE-{s[:4]}-{s[4:8]}" if len(s) == 8 else ""

def err(msg, status=400):
    return jsonify({"error": msg}), status

@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    if request.path.startswith("/api/"):
        r.headers["Cache-Control"] = "no-store"
    return r

# ---------- sitio ----------
@app.route("/assets/config.js")
def config_js():
    js = "window.AE_CONFIG=%s;" % ('{"api":"","wa":"%s"}' % WA_NUMBER)
    return Response(js, mimetype="text/javascript", headers={"Cache-Control": "no-store"})

@app.route("/")
def home():
    return send_from_directory(app.static_folder, "index.html")

# ---------- API pública ----------
@app.post("/api/reservas")
def crear():
    if limited("crear", 6, 600):
        return err("Demasiados intentos. Espera unos minutos.", 429)
    b = request.get_json(silent=True) or {}
    slug = str(b.get("slug", ""))
    nombre = " ".join(str(b.get("nombre", "")).split())
    tel = str(b.get("tel", "")).strip()
    nota = str(b.get("nota", "")).strip()[:300]
    fecha = str(b.get("fecha", ""))
    hora = str(b.get("hora", ""))
    if slug not in SERVICIOS:
        return err("Servicio no válido.")
    if not (2 <= len(nombre) <= 80):
        return err("Escribe tu nombre.")
    digits = re.sub(r"\D", "", tel)
    if not (8 <= len(digits) <= 15) or len(tel) > 25:
        return err("Escribe un teléfono válido.")
    try:
        d = date.fromisoformat(fecha)
    except ValueError:
        return err("Fecha no válida.")
    if d < datetime.now(TZ).date():
        return err("Elige una fecha desde hoy.")
    if hora not in slots(fecha):
        return err("Ese horario no está disponible.")
    for _ in range(5):
        code = new_code()
        try:
            with engine.begin() as c:
                c.execute(text(
                    "INSERT INTO reservas (code,nombre,tel,slug,serv,fecha,hora,nota,estado,creada) "
                    "VALUES (:code,:nombre,:tel,:slug,:serv,:fecha,:hora,:nota,'pendiente',:creada)"),
                    dict(code=code, nombre=nombre, tel=tel, slug=slug, serv=SERVICIOS[slug],
                         fecha=fecha, hora=hora, nota=nota, creada=datetime.now(TZ).isoformat(timespec="seconds")))
            return jsonify({"code": code}), 201
        except IntegrityError:
            with engine.begin() as c:
                busy = c.execute(text("SELECT 1 FROM reservas WHERE fecha=:f AND hora=:h AND estado<>'cancelada'"),
                                 dict(f=fecha, h=hora)).first()
            if busy:
                return err("Ese horario ya fue reservado. Elige otro.", 409)
    return err("No pudimos guardar la reserva. Inténtalo de nuevo.", 500)

@app.get("/api/reservas/<code>")
def seguimiento(code):
    if limited("seg", 12, 60):
        return err("Demasiados intentos. Espera unos segundos.", 429)
    code = norm_code(code)
    if not CODE_RE.match(code):
        return err("No encontrado.", 404)
    with engine.begin() as c:
        r = c.execute(text("SELECT serv,fecha,hora,estado FROM reservas WHERE code=:c"), dict(c=code)).first()
    if not r:
        return err("No encontrado.", 404)
    # solo lo mínimo: nunca teléfono, nombre ni nota
    return jsonify({"serv": r.serv, "fecha": r.fecha, "hora": r.hora, "estado": r.estado})

@app.get("/api/disponibilidad")
def disponibilidad():
    fecha = request.args.get("fecha", "")
    try:
        date.fromisoformat(fecha)
    except ValueError:
        return err("Fecha no válida.")
    with engine.begin() as c:
        rows = c.execute(text("SELECT hora FROM reservas WHERE fecha=:f AND estado<>'cancelada'"), dict(f=fecha)).all()
    ocupadas = [r.hora for r in rows]
    return jsonify({"ocupadas": ocupadas, "libres": [h for h in slots(fecha) if h not in ocupadas]})

# ---------- API de la dueña y el equipo ----------
def admin_ok():
    if not ADMIN_TOKEN:
        return False
    tok = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    return secrets.compare_digest(tok, ADMIN_TOKEN)

@app.get("/api/admin/reservas")
def admin_lista():
    if limited("adm", 60, 60):
        return err("Demasiados intentos.", 429)
    if not admin_ok():
        return err("No autorizado.", 401)
    desde = request.args.get("desde") or datetime.now(TZ).date().isoformat()
    hasta = request.args.get("hasta") or "9999-12-31"
    with engine.begin() as c:
        rows = c.execute(text("SELECT code,nombre,tel,serv,fecha,hora,nota,estado,creada FROM reservas "
                              "WHERE fecha>=:d AND fecha<=:h ORDER BY fecha,hora"), dict(d=desde, h=hasta)).mappings().all()
    return jsonify([dict(r) for r in rows])

@app.patch("/api/admin/reservas/<code>")
def admin_estado(code):
    if limited("adm", 60, 60):
        return err("Demasiados intentos.", 429)
    if not admin_ok():
        return err("No autorizado.", 401)
    estado = (request.get_json(silent=True) or {}).get("estado")
    if estado not in ESTADOS:
        return err("Estado no válido.")
    try:
        with engine.begin() as c:
            n = c.execute(text("UPDATE reservas SET estado=:e WHERE code=:c"), dict(e=estado, c=norm_code(code))).rowcount
    except IntegrityError:
        return err("Ese horario ya tiene otra reserva activa.", 409)
    return jsonify({"ok": True}) if n else err("No encontrado.", 404)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
