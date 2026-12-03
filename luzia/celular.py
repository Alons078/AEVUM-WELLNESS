import os, re, subprocess
import jarvis

HOST = os.environ.get("JARVIS_CEL", "")
PUERTO = os.environ.get("JARVIS_CEL_PUERTO", "8022")
ORIGEN = os.environ.get("JARVIS_CEL_ORIGEN", "/sdcard/DCIM/Camera/")
RE = re.compile(r"\b(trae|traer|sube|subir|pasa|pasar|descarga|copia)\w*\b.*\b(fotos?|videos?)\b.*\b(celular|m[oó]vil|cel)\b")


def traer_fotos() -> str:
    if not HOST:
        return "Falta JARVIS_CEL (usuario@ip)."
    destino = jarvis.BASE / "celular" / "Camera"
    destino.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(
            ["rsync", "-a", "--ignore-existing", "--stats",
             "-e", f"ssh -p {PUERTO} -o ConnectTimeout=5 -o BatchMode=yes",
             f"{HOST}:{ORIGEN}", str(destino) + "/"],
            capture_output=True, text=True, timeout=1800)
    except Exception as e:
        return f"Error: {e}"
    if r.returncode != 0:
        return "No pude conectar con el celular: " + (r.stderr.strip()[-150:] or "sin detalle")
    m = re.search(r"Number of regular files transferred: (\d+)", r.stdout)
    return f"Listo: {m.group(1) if m else '?'} archivos nuevos en celular/Camera."


def atajo(texto):
    return traer_fotos() if RE.search((texto or "").lower()) else None
