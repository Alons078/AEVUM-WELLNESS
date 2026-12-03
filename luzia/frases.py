import random
import re
from datetime import datetime, time as hora_t, timedelta

import alarmas
import asistente
import tvstick

NUM = {"una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7,
       "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12}
RE_NUM = re.compile(r"\b(" + "|".join(NUM) + r")\b")

SALUDO = re.compile(r"^(?:muy )?buen(?:os|as)? (dias?|tardes?|noches?)\b")
RE_ABS = re.compile(r"\b(?:a|de) las? (\d{1,2})(?::(\d{2}))?\b(.*)")
RE_SUELTA = re.compile(r"^(?:(?:si|claro|bueno|por favor|ok|dale) )*(?:las? )?(\d{1,2})(?::(\d{2}))?\b(.*)")
RE_REL = re.compile(r"\ben (\d{1,3}) (minutos?|min|horas?)\b")
RE_ALARMA = re.compile(r"\b(despertador\w*|alarma\w*)\b")
RE_DESPIERTA = re.compile(r"\b(despiert\w*|despertar\w*|despertador\w*)\b")
RE_VERBO = re.compile(r"\b(despiert\w*|despertar\w*|despertador\w*|alarma\w*|avisa\w*|recuerd\w*)\b")
RE_EXCLUIR = re.compile(r"\b(si|alguien|cuando|avisale\w*|dile|digale)\b")
RE_CANCELAR = re.compile(r"\b(cancel\w*|borr\w*|quit\w*|elimin\w*|apag\w*|desactiv\w*)\b")
RE_TELE = re.compile(r"\b(tele|tv|television|televisor|stick)\b")
RE_ON = re.compile(r"\b(prend\w*|encend\w*|enciend\w*|activ\w*|pon|pone|ponme|poner)\b")
RE_OFF = re.compile(r"\b(apag\w*|desactiv\w*)\b")
RE_MEDIA = re.compile(r"\b(musica|cancion\w*|playlist|youtube|netflix|spotify|prime|disney)\b")
RE_CONECTAR = re.compile(r"\bconect\w*\b")
RE_MOSTRAR = re.compile(r"\b(mostr\w*|muestr\w*|abr\w*)\b")
RE_TIEMPO = re.compile(
    r"\b(?:a las?|en) (?:\d{1,2}(?::\d{2})?|una|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce)"
    r"(?: ?(?:horas?|minutos?|min))?(?: y media| y cuarto)?"
    r"(?: de la (?:ma[ñn]ana|tarde|noche|madrugada)| ?[ap]\.? ?m\.?)?", re.I)

RE_SALIR = re.compile(r"\b(voy a salir|ya me voy|salgo un rato|voy a la calle)\b")
RE_ALGUIEN = re.compile(r"\bavis\w*\b.*\b(si|cuando)\b.*\b(vien\w*|lleg\w*|toc\w*|timbre\w*)")

DIAS_V = ["Buenos días, {n}. Aquí estoy, más despierto que el sol.",
          "Buenos días, {n}. Qué gusto saludarla.",
          "Buenos días, {n}. Ya me tomé mi café imaginario."]
TARDES_V = ["Buenas tardes, {n}. Son las {h}. Aquí sigo, sin moverme del sitio.",
            "Buenas tardes, {n}. Son las {h}. ¿En qué puedo servirle?",
            "Buenas tardes, {n}. Son las {h}. El día va avanzando y yo, firme."]


def _n(t):
    s = asistente._sin_tildes(t)
    s = re.sub(r"[^\w\s:]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _numeros(n):
    return RE_NUM.sub(lambda m: str(NUM[m.group(1)]), n)


def _manana(n):
    return bool(re.search(r"(?<!de la )\bmanana\b", n))


def _hm(n, suelta=False):
    m = RE_ABS.search(n) or (RE_SUELTA.match(n) if suelta else None)
    if not m:
        return None
    h, mi, resto = int(m.group(1)), int(m.group(2) or 0), m.group(3)[:40]
    y = re.match(r" y (\d{2})\b", resto)
    if y:
        mi = int(y.group(1))
    elif resto.startswith(" y media"):
        mi = 30
    elif resto.startswith(" y cuarto"):
        mi = 15
    elif resto.startswith(" menos cuarto"):
        h, mi = (h - 1) or 12, 45
    if h > 24 or mi > 59:
        return None
    if re.search(r"\b(pm|p m)\b|de la (tarde|noche)", resto):
        marca = "pm"
    elif re.search(r"\b(am|a m)\b|de la (manana|madrugada)", resto):
        marca = "am"
    else:
        marca = None
    if "mediodia" in resto:
        h, mi, marca = 12, 0, "pm"
    return h, mi, marca


def _dt(n, ahora, solo_am, suelta=False):
    m = RE_REL.search(n)
    if m:
        k = int(m.group(1))
        return ahora + (timedelta(minutes=k) if m.group(2).startswith("min") else timedelta(hours=k))
    if re.search(r"\ben media hora\b", n):
        return ahora + timedelta(minutes=30)
    hm = _hm(n, suelta)
    if not hm:
        return None
    h, mi, marca = hm
    if h >= 13 or h == 0:
        cands = [(h % 24, mi)]
    elif marca == "pm":
        cands = [((h % 12) + 12, mi)]
    elif marca == "am":
        cands = [(h % 12, mi)]
    elif solo_am:
        cands = [(h if h == 12 else h % 12, mi)]
    else:
        cands = [(h % 12, mi), ((h % 12) + 12, mi)]
    dia0 = ahora.date() + timedelta(days=1 if _manana(n) else 0)
    futuros = []
    for hh, mm in cands:
        dt = datetime.combine(dia0, hora_t(hh, mm))
        if dt <= ahora + timedelta(seconds=30):
            dt += timedelta(days=1)
        futuros.append(dt)
    return min(futuros)


def _cuando(dt, ahora):
    hhmm = dt.strftime("%H:%M")
    d = (dt.date() - ahora.date()).days
    if d == 0:
        return f"hoy a las {hhmm}"
    if d == 1:
        return f"mañana a las {hhmm}"
    return f"el {asistente.DIAS[dt.weekday()]} {dt.day} a las {hhmm}"


def _hablada(dt):
    h = dt.hour % 12 or 12
    parte = "de la mañana" if dt.hour < 12 else "de la tarde" if dt.hour < 19 else "de la noche"
    hora = f"{h} {parte}" if dt.minute == 0 else f"{h} con {dt.minute:02d} {parte}"
    return ("Es la " if h == 1 else "Son las ") + hora


def _nota(texto):
    m = re.search(r"\b(?:para|que)\s+(.+)$", texto, re.I | re.S)
    if not m:
        return ""
    s = RE_TIEMPO.sub("", m.group(1))
    return re.sub(r"\s+", " ", s).strip(" ,.;¿?¡!")[:80]


def _crear(pid, nombre, dt, diaria, nota, voz, ahora):
    hora = _hablada(dt)
    if nota:
        titulo, mensaje, hablado = "Recordatorio", f"{nombre}, le recuerdo: {nota}. {hora}.", f"{nombre}, le recuerdo: {nota}."
    else:
        saludo = "Buenos días" if dt.hour < 12 else "Buenas tardes" if dt.hour < 19 else "Buenas noches"
        titulo = "Despertador"
        mensaje = f"{saludo}, {nombre}. {hora}. Es la hora que me pidió."
        hablado = mensaje
    wav = None
    if voz:
        try:
            wav = voz(hablado)
        except Exception:
            wav = None
    alarmas.crear(pid, dt.timestamp(), titulo, mensaje, hablado, diaria, wav)
    cuando = _cuando(dt, ahora)
    cola = " Todos los días." if diaria else ""
    if nota:
        return f"Listo, {nombre}. Se lo recordaré {cuando}.{cola}"
    return f"Listo, {nombre}. Despertador puesto para {cuando}.{cola}"


def _saludo(momento, nombre, est, ahora):
    if momento.startswith("dia"):
        return random.choice(DIAS_V).format(n=nombre) + "\n" + asistente.buenos_dias()
    hhmm = ahora.strftime("%H:%M")
    if momento.startswith("tarde"):
        return random.choice(TARDES_V).format(n=nombre, h=hhmm)
    est["espera"] = {"tipo": "alarma"}
    return f"Buenas noches, {nombre}. Son las {hhmm}. ¿Le dejo algún despertador?"


def _alarmas(n, texto, perfil, est, voz, ahora):
    pid, nombre = perfil["id"], perfil["nombre"]
    if RE_ALARMA.search(n) and RE_CANCELAR.search(n):
        hm = _hm(n)
        pred = (lambda dt: dt.minute == hm[1] and dt.hour % 12 == hm[0] % 12) if hm else None
        k = alarmas.cancelar(pid, pred)
        if k == 0:
            return f"No tiene ningún despertador pendiente, {nombre}."
        return f"Listo, {nombre}. Cancelé {k} despertador{'es' if k != 1 else ''}."
    despierta = bool(RE_DESPIERTA.search(n))
    if RE_VERBO.search(n) and not (RE_EXCLUIR.search(n) and not despierta):
        dt = _dt(n, ahora, solo_am=despierta)
        if dt:
            diaria = bool(re.search(r"todos los dias|cada dia|diari", n))
            return _crear(pid, nombre, dt, diaria, "" if despierta else _nota(texto), voz, ahora)
    if RE_ALARMA.search(n) and re.search(r"\b(que|cuales|cuantos|cuantas|mis|tengo|hay)\b", n):
        lista = alarmas.listar(pid)
        if not lista:
            return f"No tiene ningún despertador pendiente, {nombre}."
        cuando = [_cuando(datetime.fromtimestamp(a["ts"]), ahora) for a in lista]
        plural = "despertadores" if len(lista) != 1 else "despertador"
        return f"Tiene {len(lista)} {plural}: " + "; ".join(cuando) + "."
    return None


def _pendientes(n, nombre):
    """Funciones que todavía no existen (cámaras, timbre): se dice la verdad en vez de dejar que el modelo invente."""
    if RE_SALIR.search(n):
        return (f"Que le vaya bien, {nombre}. Las cámaras y las alertas todavía no están "
                "conectadas, Alonso las está preparando. Cierre bien la puerta.")
    if RE_ALGUIEN.search(n):
        return (f"Todavía no puedo avisarle cuando llegue alguien, {nombre}. "
                "Alonso lo está preparando.")
    return None


def _tv_accion(accion, n, nombre, est):
    # La tele de la señora es una sola: la de la TV Stick. No se le pregunta cuál.
    if re.search(r"\blg\b", n):
        return f"Esa tele grande no la manejo yo, {nombre}. Si quiere, Alonso la puede ayudar."
    if accion == "apagar":
        return tvstick.tv_stick_apagar()
    if accion == "conectar":
        return tvstick.tv_stick_conectar()
    if accion == "mostrar":
        return tvstick.tv_stick_mostrar()
    return tvstick.tv_stick_encender()


def _tv(n, nombre, est):
    if not RE_TELE.search(n):
        return None
    if RE_OFF.search(n):
        return _tv_accion("apagar", n, nombre, est)
    if RE_ON.search(n):
        return _tv_accion("encender", n, nombre, est)
    if RE_CONECTAR.search(n):
        return _tv_accion("conectar", n, nombre, est)
    if RE_MOSTRAR.search(n):
        return _tv_accion("mostrar", n, nombre, est)
    return None


def _seguimiento(espera, n, perfil, est, voz, ahora):
    pid, nombre = perfil["id"], perfil["nombre"]
    if espera["tipo"] == "tv":
        if re.search(r"\blg\b", n) or re.search(r"\b(la otra|la grande)\b", n):
            return _tv_accion(espera["accion"], "lg", nombre, est)
        if re.search(r"\bstick\b", n):
            return _tv_accion(espera["accion"], "stick", nombre, est)
        return None
    if espera["tipo"] == "alarma":
        if re.match(r"^(no|nada|gracias|asi esta bien)\b", n):
            return f"Muy bien, {nombre}. Que descanse."
        dt = _dt(n, ahora, solo_am=True, suelta=True)
        if dt:
            return _crear(pid, nombre, dt, False, "", voz, ahora)
        if re.match(r"^(si|claro|por favor|ok|bueno|dale)\b", n):
            est["espera"] = {"tipo": "alarma"}
            return "¿A qué hora la despierto?"
    return None


def resolver(texto, perfil, est, voz=None, ahora=None):
    ahora = ahora or datetime.now()
    nombre = perfil["nombre"]
    n = _numeros(_n(texto))
    espera = est.pop("espera", None)
    if espera:
        r = _seguimiento(espera, n, perfil, est, voz, ahora)
        if r is not None:
            return r
    m = SALUDO.match(n)
    if m and len(n.split()) <= 5:
        return _saludo(m.group(1), nombre, est, ahora)
    r = _alarmas(n, texto, perfil, est, voz, ahora)
    if r is not None:
        return r
    r = _pendientes(n, nombre)
    if r is not None:
        return r
    r = tvstick.atajo_app(texto)
    if r is not None:
        return r
    if RE_MEDIA.search(n):
        return None
    return _tv(n, nombre, est)
