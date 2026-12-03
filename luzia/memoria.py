import json
import re
import unicodedata

import perfiles

DIR = perfiles.RAIZ
DIR.mkdir(exist_ok=True)
MAX_MSGS = 40


def _hist():
    return perfiles.carpeta() / "historial.json"


def _hechos():
    return perfiles.carpeta() / "hechos.txt"


def _campo(m, k):
    return m.get(k) if isinstance(m, dict) else getattr(m, k, None)


def cargar_historial():
    try:
        return json.loads(_hist().read_text(encoding="utf-8"))
    except Exception:
        return []


def guardar_historial(mensajes):
    limpio = [
        {"role": _campo(m, "role"), "content": _campo(m, "content")}
        for m in mensajes
        if _campo(m, "role") in ("user", "assistant")
        and _campo(m, "content")
        and not _campo(m, "tool_calls")
    ][-MAX_MSGS:]
    while limpio and limpio[0]["role"] != "user":
        limpio.pop(0)
    hist = _hist()
    tmp = hist.with_suffix(".tmp")
    tmp.write_text(json.dumps(limpio, ensure_ascii=False), encoding="utf-8")
    tmp.replace(hist)


MAX_PROMPT = 80  # hechos que entran al prompt; si hay más, van primero los relacionados con lo que se habla

REGLAS = (
    "MEMORIA: cuando el usuario te pida acordarte de algo (de una persona, un gusto, una costumbre), "
    "guárdalo con recordar y confírmalo en una frase corta. Los datos guardados que aparecen abajo "
    "son verdad para ti: úsalos sin que te los repitan, y nunca digas que no recuerdas algo que está ahí. "
)

_PRIMERA = re.compile(r"\b(me|mi|mis|mío|mia|mía|soy|tengo|estoy|yo)\b", re.I)
_MUSICA = re.compile(r"m[uú]sica|canci[oó]n|canciones|cantante|banda|escuchar|playlist|artista|disco", re.I)
_TIEMPO = re.compile(r"\b(a las? \d|en \d+ ?(min|hora)|ma[ñn]ana|despiert|alarma)", re.I)
_ATAJO = re.compile(
    r"^\s*(?:h[eé]ctor[\s,]+)?(?:acu[eé]rdate|rec[uú]erdalo|recuerda|no (?:te )?olvides|an[oó]ta(?:lo)?)"
    r"\b[\s,:]*(?:de\s+|que\s+)?(.+?)[.!\s]*$", re.I | re.S)


def _sin(s):
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _lineas():
    f = _hechos()
    if not f.is_file():
        return []
    return [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]


def hechos(texto=""):
    lineas = _lineas()
    if not lineas:
        return ""
    if len(lineas) > MAX_PROMPT:
        pal = {w for w in re.findall(r"\w{4,}", _sin(texto))}
        rel = [i for i, l in enumerate(lineas) if pal & set(re.findall(r"\w{4,}", _sin(l)))]
        elegidos = set(rel[-MAX_PROMPT // 2:]) | set(range(len(lineas) - MAX_PROMPT // 2, len(lineas)))
        lineas = [l for i, l in enumerate(lineas) if i in elegidos]
    return "\n\nDatos guardados que debes recordar:\n" + "\n".join(f"- {l}" for l in lineas)


def recordar(dato: str, sobre: str = "") -> str:
    """Guarda un dato para recordarlo siempre. Úsala cuando el usuario pida acordarte de algo.

    Args:
        dato: Frase corta y completa con lo que hay que recordar, por ejemplo "A Miriam le gusta la salsa".
        sobre: Opcional: la persona o el tema de que trata el dato, por ejemplo "Miriam".
    """
    dato = dato.strip().replace("\n", " ")
    if not dato:
        return "Error: falta el dato."
    if sobre.strip() and _sin(sobre) not in _sin(dato):
        dato = f"{sobre.strip()}: {dato}"
    if any(_sin(l) == _sin(dato) for l in _lineas()):
        return "Ya lo tenía guardado."
    with _hechos().open("a", encoding="utf-8") as f:
        f.write(dato + "\n")
    return "Guardado."


def atajo(texto):
    """"Acuérdate de que..." sin pasar por el modelo: se guarda al instante y de forma fiable.

    Los gustos de música los maneja musica.py (necesitan estructura), y los avisos con hora, las alarmas."""
    m = _ATAJO.match(texto or "")
    if not m or _MUSICA.search(texto) or _TIEMPO.search(texto):
        return None
    dato = m.group(1).strip()
    if len(dato) < 4:
        return None
    if _PRIMERA.search(dato):
        dato += f" (lo dijo {perfiles.actual()['nombre']})"
    return "Anotado." if recordar(dato) == "Guardado." else "Eso ya lo tenía anotado."


def olvidar(texto: str) -> str:
    """Borra los datos guardados que contengan el texto indicado. Úsala solo si el usuario pide olvidar algo.

    Args:
        texto: Palabra o frase que aparece en el dato a olvidar.
    """
    f = _hechos()
    if not f.is_file():
        return "No hay datos guardados."
    lineas = f.read_text(encoding="utf-8").splitlines()
    quedan = [l for l in lineas if texto.lower() not in l.lower()]
    f.write_text("\n".join(quedan) + ("\n" if quedan else ""), encoding="utf-8")
    return f"Olvidados: {len(lineas) - len(quedan)}"
