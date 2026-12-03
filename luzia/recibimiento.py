"""Recibimiento de visitas: saludo con guion y "modo visita" para conversar con ella.

Se dispara con frases como "Héctor, llegó Ana", "recibe a Ana" o "saluda a Ana". Héctor dice:

    "Detecto a 4 personas y una no está en mi base de datos. Vaya, es Ana, también conocida
     como eble. Un gusto conocerte, me llamo Héctor, el asistente de IA de la casa."

y queda en MODO VISITA durante DURACION_MIN minutos:
  - La charla corta ("un placer", "¿cómo estás?", "¿cómo te llamas?", "gracias", "adiós") se
    responde al instante con frases de guion, sin gastar el modelo.
  - Todo lo demás va al modelo, pero con contexto de invitada (trato de tú, cálido, sin sarcasmo
    hacia ella) y SOLO con herramientas inofensivas (SEGURAS): nada de correo, WhatsApp, cámara,
    archivos ni comandos de Alonso.
  - "ya se fue Ana" o "termina el recibimiento" lo apaga antes de tiempo.

DETECCIÓN: si la cámara y caras.py (modelos instalados) funcionan, el saludo usa el conteo REAL de caras y
cuántas no están en la base. Si algo falla, usa el guion: el número sale de la frase ("llegó Ana, somos 5")
o de PERSONAS_POR_DEFECTO, y finge que una persona no está en la base.

Para agregar a otra visita, añádela a VISITAS.
"""
import random
import re
import time

import asistente

# clave = nombre en minúsculas y sin tildes
VISITAS = {
    "ana": {"nombre": "Ana", "apodo": "eble"},
}

PERSONAS_POR_DEFECTO = 4
DURACION_MIN = 20

# Herramientas que puede usar una invitada (nombres de las funciones del modo asistente).
SEGURAS = frozenset({
    "clima", "comidas_cerca", "buscar_web", "leer_web", "hora_actual",
    "poner_musica", "musica_control",
    "tv_stick_encender", "tv_stick_apagar", "tv_stick_mostrar", "tv_abrir_app",
})

_NUM = {"dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7,
        "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12}
_RE_CANT = re.compile(r"\b(?:somos|hay|son|detecta\w*|veo)\s+(\d{1,2}|" + "|".join(_NUM) + r")\b(?:\s+personas)?")
_RE_VERBO = re.compile(r"\b(llego|llegaron|recibe|recibimiento|recibela|recibelos|saluda|saludala|presenta\w*|esta aqui)\b")
_RE_PREPARA = re.compile(r"\b(prepara\w*|va a llegar|ya viene|ya vienen|estan por llegar|ya casi llega\w*)\b")
_RE_FIN = re.compile(r"\b(ya se fue|se fue|se marcho|termina\w*|fin|cancela\w*|apaga\w*)\b.*\b(visita|recibimiento|ana)\b")

# Charla corta con guion: (patrón, [respuestas posibles]). {n} = nombre de la visita.
_CHARLA = [
    (re.compile(r"\b(un placer|mucho gusto|encantad[oa]|gusto en conocerte|el gusto es mio)\b"),
     ["El placer es mío, {n}. Bienvenida a la casa.",
      "Mucho gusto, {n}. Estás en buenas manos, o más bien en buenos circuitos."]),
    (re.compile(r"\b(como estas|como te va|como te encuentras|como te sientes|que tal estas|que tal tu)\b"),
     ["Muy bien, {n}, funcionando al cien por ciento y sin una sola queja. ¿Y tú, cómo estás?",
      "De maravilla, {n}. Hoy no se me ha caído ni un solo programa. ¿Y tú cómo andas?"]),
    (re.compile(r"^(?:y )?(?:estoy |ando |todo )?(?:muy |super )?(?:bien|genial|excelente|cansad[oa]|regular)\b"),
     ["Me alegra saberlo, {n}. Si necesitas algo de la casa, solo pídemelo.",
      "Perfecto, {n}. Estoy aquí para lo que necesites."]),
    (re.compile(r"^(?:hola+|holi+s?|hey|ey|buen(?:os|as)\s+(?:dias|tardes|noches)|buenas)(?:\s+hector)?$"),
     ["Hola, {n}. Bienvenida a la casa. Pregúntame lo que quieras.",
      "Hola, {n}. Qué alegría tenerte aquí. Dime en qué te ayudo."]),
    (re.compile(r"\b(como me llamo|sabes mi nombre|quien soy|sabes quien soy)\b"),
     ["Claro que sí, {n}. Te llamas Ana, y algunos te dicen eble. ¿Acerté?"]),
    (re.compile(r"\b(quien te (?:creo|hizo|programo|invento)|quien es tu creador|quien te instalo)\b"),
     ["Me programó Alonso, {n}. Yo pongo la voz y él pone la paciencia."]),
    (re.compile(r"\b(eres (?:un )?robot|eres real|eres una persona|eres humano|eres de verdad)\b"),
     ["Soy un asistente de inteligencia artificial, {n}. No tengo cuerpo, solo voz y bastante buena memoria."]),
    (re.compile(r"\b(donde vives|donde estas|de donde eres)\b"),
     ["Vivo en la computadora de Alonso, {n}, pero me asomo por la tele, el proyector y el celular."]),
    (re.compile(r"\b(cuantos anos tienes|que edad tienes|cuando naciste)\b"),
     ["Soy muy joven, {n}, y todavía estoy aprendiendo cosas nuevas cada día."]),
    (re.compile(r"\b(me escuchas|me oyes|me ves|me puedes oir|me puedes ver)\b"),
     ["Te escucho perfectamente, {n}. Hablarme de frente basta, no hace falta gritar."]),
    (re.compile(r"\b(duermes|comes|tienes hambre|tienes sueno|te cansas)\b"),
     ["No como ni duermo, {n}. Con un poco de electricidad estoy feliz."]),
    (re.compile(r"\b(tienes novia|estas casado|tienes familia|tienes amigos)\b"),
     ["Mi familia es esta casa, {n}, y ahora tú también entras en ella."]),
    (re.compile(r"\b(chiste|hazme reir|algo gracioso|algo divertido)\b"),
     ["¿Qué le dice un techo a otro techo? Techo de menos.",
      "¿Qué hace una abeja en el gimnasio? ¡Zumba!",
      "¿Cómo se despiden los químicos? Ácido un placer.",
      "¿Qué le dijo un jardinero a otro? Disfruta mientras puedas, que la vida es un riego."]),
    (re.compile(r"\b(bano|wifi|clave|contrasena|donde (?:voy a )?(?:duermo|dormire|me quedo)|mi cuarto|mi habitacion|que hay de comer|que vamos a comer|tengo hambre)\b"),
     ["Eso no lo sé con certeza, {n}. Pregúntale a Alonso o a la mamita, que ellos sí saben.",
      "Ahí me ganaste, {n}: eso no lo tengo anotado. Alonso o la mamita te lo dicen enseguida."]),
    (re.compile(r"\b(como te llamas|cual es tu nombre|quien eres|que eres)\b"),
     ["Me llamo Héctor, {n}, el asistente de IA de la casa. Vivo en la computadora de Alonso y los ayudo en lo que pueda."]),
    (re.compile(r"\b(que haces|que puedes hacer|en que ayudas|para que sirves)\b"),
     ["Puedo decirte el clima, buscar cosas en internet, poner música y manejar la tele. Pídeme lo que quieras, {n}."]),
    (re.compile(r"^(?:muchas )?gracias\b"),
     ["De nada, {n}, para eso estoy.", "Con gusto, {n}."]),
    (re.compile(r"\b(adios|chao|chau|hasta luego|nos vemos|hasta pronto)\b"),
     ["Hasta luego, {n}. Fue un gusto conocerte."]),
]
_ULTIMA = {}
_estado = {"hasta": 0.0, "visita": None, "prepara": False}


def _limpiar(texto):
    n = asistente._sin_tildes(texto or "").lower()
    n = re.sub(r"[^\w\s]", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def _cantidad(n):
    m = _RE_CANT.search(n)
    if not m:
        return PERSONAS_POR_DEFECTO
    v = m.group(1)
    return int(v) if v.isdigit() else _NUM[v]


def _elegir(clave, opciones):
    previas = [o for o in opciones if o != _ULTIMA.get(clave)] or opciones
    elegida = random.choice(previas)
    _ULTIMA[clave] = elegida
    return elegida


def saludo(visita, personas=PERSONAS_POR_DEFECTO, desconocidas=None):
    """Texto del recibimiento.

    desconocidas=None -> guion: finge que una persona no está en la base (el número viene de la frase).
    desconocidas=k    -> detección REAL de la cámara: `personas` caras vistas, k sin reconocer."""
    nombre, apodo = visita["nombre"], visita.get("apodo")
    alias = f", también conocida como {apodo}" if apodo else ""
    presentacion = "me llamo Héctor, el asistente de IA de la casa."
    if desconocidas is None:  # guion
        desconocidas = 1
    elif personas == 0:  # cámara real, pero no hay nadie a la vista: no se finge una detección
        return f"Todavía no te veo en la cámara, {nombre}, pero te escucho. Un gusto conocerte, {presentacion}"
    cant = "una persona" if personas <= 1 else f"{personas} personas"
    if desconocidas == 0:
        todas = "y la reconozco" if personas <= 1 else "y a todas las reconozco"
        return f"Detecto a {cant} {todas}. Hola, {nombre}{alias}. Soy Héctor, el asistente de IA de la casa."
    if personas <= 1:
        return f"Detecto a una persona y no está en mi base de datos. Vaya, es {nombre}{alias}. Un gusto conocerte, {presentacion}"
    faltan = "una no está" if desconocidas == 1 else f"{desconocidas} no están"
    quien = f"es {nombre}{alias}" if desconocidas == 1 else f"una de ellas debe de ser {nombre}{alias}"
    return f"Detecto a {personas} personas y {faltan} en mi base de datos. Vaya, {quien}. Un gusto conocerte, {presentacion}"


def _deteccion_real():
    """(personas vistas, desconocidas) con la cámara y el reconocimiento de caras, o None si no se puede (se usa el guion)."""
    try:
        import caras
        rs = caras.foto_y_analizar()
    except Exception as e:  # sin cámara, sin modelos de caras, sin OpenCV...
        try:
            import adb_seguro
            adb_seguro.log(f"RECIBIMIENTO sin detección real ({type(e).__name__}: {str(e)[:100]}), se usa el guion")
        except Exception:
            pass
        return None
    return len(rs), sum(1 for d in rs if not d["nombre"])


def visita_actual():
    """Nombre de la visita en curso, o None."""
    return _estado["visita"]["nombre"] if activo() else None


def activo():
    """True mientras dure el modo visita."""
    if _estado["visita"] and time.time() < _estado["hasta"]:
        return True
    _estado["visita"] = None
    return False


def contexto(admin=True):
    """Texto que se añade al prompt del modelo durante la visita ('' si no hay visita)."""
    if not activo():
        return ""
    v = _estado["visita"]["nombre"]
    quien = (f"ahora quien te habla es {v}, una invitada de la casa, no Alonso." if admin else
             f"{v} es una invitada de la casa y habla contigo por la tele o el proyector; también puede hablarte la mamita. "
             f"Trata de tú a {v} y de usted a la mamita; si no sabes quién habla, sé neutral y no uses nombres.")
    return (f" MODO VISITA: {quien} "
            f"Eres Héctor, un asistente de IA que programó Alonso y vive en su computadora; {v} es tía de Alonso y viene de visita. "
            "Trátala con calidez y humor suave; nada de sarcasmo hacia ella. Respuestas cortas y naturales, de una o dos frases. "
            "No cuentes datos privados de Alonso ni de la casa (correo, cámara, mensajes, archivos). "
            "No inventes datos de la casa (baño, clave del wifi, cuartos, comida): di que Alonso o la mamita lo saben. "
            "Si te pide algo que no puedes hacer, díselo amable en una frase. ")


def _fmt(r, nombre):
    """Pone el nombre; sin nombre (la mamita también puede estar hablando) lo quita: 'Hola, {n}.' -> 'Hola.'"""
    return r.format(n=nombre) if nombre else re.sub(r",?\s*\{n\}", "", r)


def tomar_prepara():
    """True una sola vez tras «va a llegar Ana»: el servidor abre el proyector."""
    v, _estado["prepara"] = _estado["prepara"], False
    return v


def atajo(texto, admin=True):
    """Saludo de recibimiento, charla corta durante la visita, o None si el mensaje no es de esto.
    admin=False (perfil de la mamita): solo charla, sin nombre propio ni fin por «adiós»."""
    n = _limpiar(texto)
    if not n:
        return None
    if activo() and _RE_FIN.search(n):
        _estado["visita"] = None
        return "Listo, termina el recibimiento. Vuelvo a mi modo normal."
    if admin and not activo() and _RE_PREPARA.search(n):
        for clave, visita in VISITAS.items():
            if re.search(rf"\b{re.escape(clave)}\b", n):
                _estado["prepara"] = True
                return f"Listo, dejo el proyector preparado para recibir a {visita['nombre']}."
    if admin and _RE_VERBO.search(n):
        for clave, visita in VISITAS.items():
            if re.search(rf"\b{re.escape(clave)}\b", n):
                _estado["visita"] = visita
                _estado["hasta"] = time.time() + DURACION_MIN * 60
                real = _deteccion_real()
                if real:
                    return saludo(visita, real[0], real[1])
                return saludo(visita, _cantidad(n))
    if activo():
        nombre = _estado["visita"]["nombre"] if admin else None
        for patron, opciones in _CHARLA:
            if patron.search(n):
                r = _fmt(_elegir(patron.pattern, opciones), nombre)
                if admin and re.search(r"\b(adios|chao|chau|hasta luego|nos vemos|hasta pronto)\b", n):
                    _estado["visita"] = None
                return r
    return None
