import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import alarmas
import perfiles
import tvstick

NTFY = os.environ.get("JARVIS_NTFY_URL", "http://127.0.0.1:2586").rstrip("/")
CHROMECAST = os.environ.get("JARVIS_CHROMECAST", tvstick.TVSTICK.split(":")[0])
GRACIA = 600
CADA = 10


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def ntfy(pid, titulo, mensaje, prioridad=5):
    tema = perfiles.PERFILES[pid].get("ntfy", "")
    if not tema:
        log(f"{pid}: sin topic ntfy configurado")
        return False
    req = urllib.request.Request(f"{NTFY}/{tema}", data=mensaje.encode("utf-8"),
                                 headers={"Title": titulo, "Priority": str(prioridad), "Tags": "alarm_clock"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception as e:
        log(f"{pid}: ntfy falló {type(e).__name__}: {e}")
        return False


def hablar(wav):
    c = str(Path(sys.executable).parent / "catt")
    if not Path(c).exists():
        c = shutil.which("catt")
    if not c or not Path(wav).is_file():
        return False
    try:
        r = subprocess.run([c, "-d", CHROMECAST, "cast", str(wav)], capture_output=True, text=True, timeout=90)
    except Exception as e:
        log(f"catt falló {type(e).__name__}: {e}")
        return False
    if r.returncode != 0:
        log(f"catt código {r.returncode}: {(r.stdout + r.stderr).strip()[:200]}")
    return r.returncode == 0


def disparar(pid, a):
    hora = datetime.fromtimestamp(a["ts"]).strftime("%H:%M")
    ok_ntfy = ntfy(pid, a["titulo"], a["mensaje"])
    log(f"{pid}: alarma {hora} ntfy={ok_ntfy}")
    if a.get("wav"):
        if pid == "tia":
            tvstick.tv_stick_mostrar()
        ok_voz = hablar(alarmas.ruta_wav(pid, a["id"]))
        log(f"{pid}: alarma {hora} voz={ok_voz}")


def revisar():
    ahora = time.time()
    for pid in perfiles.PERFILES:
        for a in alarmas.tomar_vencidas(pid, ahora):
            if ahora - a["ts"] > GRACIA:
                hora = datetime.fromtimestamp(a["ts"]).strftime("%H:%M")
                log(f"{pid}: alarma {hora} perdida (el servicio estaba apagado)")
                ntfy(pid, "Despertador perdido", f"Se me pasó el despertador de las {hora}.", 3)
            else:
                try:
                    disparar(pid, a)
                except Exception as e:
                    log(f"{pid}: error al disparar {type(e).__name__}: {e}")
            alarmas.borrar_wav(pid, a)


if __name__ == "__main__":
    log("servicio de alarmas listo")
    while True:
        try:
            revisar()
        except Exception as e:
            log(f"error en el ciclo {type(e).__name__}: {e}")
        time.sleep(CADA)
