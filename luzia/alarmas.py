import fcntl
import json
import time
from contextlib import contextmanager
from datetime import datetime

import perfiles


def _dir(pid):
    d = perfiles.RAIZ / pid
    d.mkdir(parents=True, exist_ok=True)
    return d


def ruta_wav(pid, id):
    return _dir(pid) / "alarmas" / f"{id}.wav"


@contextmanager
def _cerrojo(pid):
    with open(_dir(pid) / "alarmas.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _leer(pid):
    try:
        return json.loads((_dir(pid) / "alarmas.json").read_text(encoding="utf-8"))
    except Exception:
        return []


def _escribir(pid, lista):
    f = _dir(pid) / "alarmas.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(lista, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def crear(pid, ts, titulo, mensaje, voz_texto, diaria=False, wav=None):
    id = int(time.time() * 1000)
    if wav:
        r = ruta_wav(pid, id)
        r.parent.mkdir(exist_ok=True)
        r.write_bytes(wav)
    a = {"id": id, "ts": ts, "titulo": titulo, "mensaje": mensaje, "voz": voz_texto,
         "diaria": bool(diaria), "wav": bool(wav)}
    with _cerrojo(pid):
        lista = _leer(pid)
        lista.append(a)
        _escribir(pid, lista)
    return a


def listar(pid):
    with _cerrojo(pid):
        return sorted(_leer(pid), key=lambda a: a["ts"])


def cancelar(pid, pred=None):
    with _cerrojo(pid):
        lista = _leer(pid)
        quedan, quitadas = [], []
        for a in lista:
            if pred is None or pred(datetime.fromtimestamp(a["ts"])):
                quitadas.append(a)
            else:
                quedan.append(a)
        _escribir(pid, quedan)
    for a in quitadas:
        ruta_wav(pid, a["id"]).unlink(missing_ok=True)
    return len(quitadas)


def borrar_wav(pid, a):
    if not a.get("diaria"):
        ruta_wav(pid, a["id"]).unlink(missing_ok=True)


def tomar_vencidas(pid, ahora):
    """Devuelve las alarmas cuya hora ya llegó. Las diarias se reprograman; las demás se quitan."""
    with _cerrojo(pid):
        lista = _leer(pid)
        vencidas, quedan = [], []
        for a in lista:
            if a["ts"] > ahora:
                quedan.append(a)
                continue
            vencidas.append(dict(a))
            if a.get("diaria"):
                while a["ts"] <= ahora:
                    a["ts"] += 86400
                quedan.append(a)
        if vencidas:
            _escribir(pid, quedan)
    return vencidas
