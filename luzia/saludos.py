"""Saludos y cortesías instantáneas: "hola", "qué tal", "gracias", "chao", "buenos días"... sin pasar por el modelo.

Solo responde si el mensaje ES un saludo y nada más: "hola, apaga la tele" sigue su camino normal.
"buenos días" de Alonso devuelve el resumen del día (fecha, clima, rutina, correo y noticias) armado en código;
"buenas tardes / noches" solo saludan con la hora. Para la tía los maneja frases.py.
"""
import difflib
import random
import re

import asistente
import contexto_diario

# Palabras con las que se le habla a Héctor; se quitan antes de comparar ("hola Héctor" == "hola").
_DIRIGIDO = re.compile(r"\b(hector|alonso|mamita|amigo|viejo|compadre)\b")

_HOLA = r"(?:hola+|holi+s?|hoal|hla|ola|hey|ey|ei|eh|oye|epa|buenas|saludos|que onda)"
_ESTADO = (r"(?:como (?:estas|esta usted|andas|anda usted|te va|le va|va todo|has estado|amaneciste)"
           r"|que tal(?: estas| andas| todo)?|todo bien|que cuentas|que hay de nuevo)")
_GRACIAS = r"(?:muchas |mil |muchisimas )?gracias(?: por todo| por eso| de nuevo)?|te lo agradezco|se lo agradezco|muy amable"
_ADIOS = r"adios|chao|chau|hasta luego|hasta pronto|hasta manana|nos vemos|que descanses"

_SOLO_LLAMADA = re.compile(r"^(?:ey|hey|ei|eh|oye|epa)$")
_RE_HOLA = re.compile(rf"^(?:{_HOLA} )*{_HOLA}(?: {_ESTADO})?$")
_RE_ESTADO = re.compile(rf"^{_ESTADO}$")
_RE_GRACIAS = re.compile(rf"^(?:{_GRACIAS})$")
_RE_ADIOS = re.compile(rf"^(?:{_HOLA} )?(?:{_ADIOS})$")
_RE_MOMENTO = re.compile(r"^(?:muy )?buen(?:os|as)? (dias?|tardes?|noches?)$")

_FRASES = {
    "alonso": {
        "hola": ["Hola, {n}. Aquí estoy.", "Hola, {n}. Dime qué necesitas.", "Buenas, {n}. Te escucho."],
        "estado": ["Todo en orden por aquí. ¿Y tú, qué tal?", "Funcionando sin quejas, que ya es bastante. ¿Y tú?",
                   "Bien, sin novedades. ¿Y tú cómo estás?"],
        "hola_estado": ["Hola, {n}. Todo en orden por aquí, ¿y tú?", "Hola, {n}. Sin quejas de mi parte. ¿Y tú qué tal?"],
        "gracias": ["De nada, {n}.", "Para eso estoy.", "Cuando quieras."],
        "adios": ["Hasta luego, {n}.", "Aquí estaré.", "Nos vemos, {n}."],
    },
    "tia": {
        "hola": ["Hola, {n}. Dígame, la escucho.", "Hola, {n}. Qué gusto saludarla.", "Hola, {n}. ¿En qué le puedo ayudar?"],
        "estado": ["Muy bien, {n}, gracias por preguntar. ¿Y usted cómo está?", "Aquí, bien y a su servicio, {n}. ¿Y usted qué tal?"],
        "hola_estado": ["Hola, {n}. Muy bien, gracias por preguntar. ¿Y usted cómo está?"],
        "gracias": ["Con mucho gusto, {n}.", "Para eso estoy, {n}.", "No hay de qué, {n}."],
        "adios": ["Hasta luego, {n}. Aquí estaré.", "Que le vaya bien, {n}."],
    },
}
_ultima = {}  # (perfil, tipo) -> última frase, para no repetir la misma dos veces seguidas


def _elegir(pid, tipo, nombre):
    opciones = _FRASES[pid][tipo]
    previa = _ultima.get((pid, tipo))
    candidatas = [f for f in opciones if f != previa] or opciones
    f = random.choice(candidatas)
    _ultima[(pid, tipo)] = f
    return f.format(n=nombre)

# Palabras que el reconocedor de voz suele partir ("h ola", "ho la", "gra cias") o escribir mal ("hoal", "holaaa").
_VOCAB = ("hola", "ola", "hey", "oye", "epa", "buenas", "saludos", "gracias", "adios", "chao", "chau",
          "buenos", "dias", "tardes", "noches", "luego", "pronto", "manana", "onda", "estas", "como", "tal", "todo", "bien", "va", "te", "le")
_VOCAB_SET = set(_VOCAB)
_APROX = ("hola", "hey", "oye", "buenas", "saludos", "gracias", "adios", "chao", "chau")


def _unir_partes(n):
    """"h ola" -> "hola", "gra cias" -> "gracias": une 2 o 3 trozos cortos si juntos forman una palabra conocida."""
    pal = n.split()
    sal, i = [], 0
    while i < len(pal):
        for k in (3, 2):
            trozo = pal[i:i + k]
            if len(trozo) == k and all(len(w) <= 4 for w in trozo) and "".join(trozo) in _VOCAB_SET \
                    and not all(w in _VOCAB_SET for w in trozo):
                sal.append("".join(trozo))
                i += k
                break
        else:
            sal.append(pal[i])
            i += 1
    return " ".join(sal)


def _corregir(n):
    """Une trozos y corrige errores leves de cada palabra ("hoal", "holla", "graicas") hacia la palabra conocida."""
    n = _unir_partes(n)
    sal = []
    for w in n.split():
        if w not in _VOCAB_SET and 3 <= len(w) <= 8 and not re.fullmatch(r"hola+|holi+s?", w):
            c = difflib.get_close_matches(w, _APROX, n=1, cutoff=0.8)
            if c:
                w = c[0]
        sal.append(w)
    return " ".join(sal)


def normalizar(texto):
    n = asistente._sin_tildes(texto or "")
    n = re.sub(r"[^\w\s]", " ", n)
    n = _DIRIGIDO.sub(" ", n)
    n = re.sub(r"\s+", " ", n).strip()
    return _corregir(n)


def _momento(momento, perfil):
    """Buenos días: resumen completo sin modelo. Tardes y noches: saludo con la hora."""
    nombre = perfil["nombre"]
    ahora = contexto_diario.ahora()
    if momento.startswith("dia"):
        partes = [f"Buenos días, {nombre}."]
        lineas = [l for l in asistente.buenos_dias().splitlines() if l.strip() and "no hay rutina guardada" not in l and "no está configurado" not in l]
        partes += lineas
        noticias = contexto_diario.resumen_noticias()
        partes.append(noticias or "Todavía no tengo noticias guardadas; si quieres, las busco en la web.")
        return "\n".join(partes)
    saludo = "Buenas tardes" if momento.startswith("tarde") else "Buenas noches"
    return f"{saludo}, {nombre}. {contexto_diario.hora_texto(ahora)}"


def responder(texto, perfil):
    """Respuesta al saludo, o None si el mensaje no es solo un saludo."""
    n = normalizar(texto)
    if len(n) > 40:
        return None
    if not n:
        # Era solo el nombre ("Héctor"): lo mismo que cuando lo llaman con "ey Héctor".
        return perfil["escucho"] if "hector" in asistente._sin_tildes(texto or "") else None
    pid = "tia" if perfil["id"] == "tia" else "alonso"
    nombre = perfil["nombre"]
    m = _RE_MOMENTO.match(n)
    if m and pid == "alonso":
        try:
            return _momento(m.group(1), perfil)
        except Exception:
            return None  # si algo falla, lo resuelve el modelo como antes
    if _SOLO_LLAMADA.match(n):
        return perfil["escucho"]
    if _RE_HOLA.match(n):
        con_estado = re.search(_ESTADO, n) is not None
        return _elegir(pid, "hola_estado" if con_estado else "hola", nombre)
    if _RE_ESTADO.match(n):
        return _elegir(pid, "estado", nombre)
    if _RE_GRACIAS.match(n):
        return _elegir(pid, "gracias", nombre)
    if _RE_ADIOS.match(n):
        return _elegir(pid, "adios", nombre)
    return None
