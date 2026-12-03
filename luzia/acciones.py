import os, shlex, shutil, subprocess, time, uuid
import jarvis

PAPELERA = jarvis.BASE / "_papelera"
pendientes = {}
nuevos = []
REGLAS = (
    "Si la petición es ambigua o afecta a varios archivos, pregunta antes de actuar. "
    "Antes de modificar un archivo, léelo. Para borrar usa la herramienta borrar: "
    "solo pide el borrado y el usuario lo confirma con un botón; no digas que ya se borró. "
)


def tomar_nuevos():
    salida = list(nuevos)
    nuevos.clear()
    return salida


def borrar(ruta: str) -> str:
    """Pide borrar un archivo o carpeta. No borra: el usuario debe confirmarlo con un botón.

    Args:
        ruta: Ruta relativa del archivo o carpeta a borrar.
    """
    destino = jarvis._seguro(ruta)
    if destino in jarvis.PERMITIDAS or destino == PAPELERA or PAPELERA in destino.parents:
        return "Error: esa ruta no se puede borrar."
    if not destino.exists():
        return f"No existe: {ruta}"
    id = uuid.uuid4().hex[:8]
    pendientes[id] = ruta
    nuevos.append({"id": id, "ruta": ruta})
    return f"Pendiente: el usuario debe confirmar el borrado de {ruta} con el botón."


def confirmar(id: str, ok: bool) -> str:
    ruta = pendientes.pop(id, None)
    if ruta is None:
        return "Esa solicitud ya no existe."
    if isinstance(ruta, tuple) and ruta[0] == "mapa":
        return _borrar_mapa(ruta[1]) if ok else f"Cancelado: borrar el mapa {os.path.basename(ruta[1])}"
    if isinstance(ruta, tuple):
        return _correr(ruta[1]) if ok else f"Cancelado: {ruta[1]}"
    if not ok:
        return f"Cancelado: {ruta}"
    origen = jarvis._seguro(ruta)
    if not origen.exists():
        return f"Ya no existe: {ruta}"
    PAPELERA.mkdir(exist_ok=True)
    shutil.move(str(origen), str(PAPELERA / f"{time.strftime('%Y%m%d-%H%M%S')}_{origen.name}"))
    return f"Movido a la papelera: {ruta}"


def _borrar_mapa(ruta):
    """Borrado definitivo (libera espacio) y solo de archivos .pmtiles dentro de apps/_mapas."""
    try:
        archivo = jarvis._seguro(ruta)
    except ValueError as e:
        return f"Error: {e}"
    carpeta = (jarvis.BASE / "apps" / "_mapas").resolve()
    if archivo.parent != carpeta or archivo.suffix != ".pmtiles":
        return "Error: esa ruta no es un mapa."
    if not archivo.is_file():
        return f"Ya no existe el mapa {archivo.stem}."
    tam = archivo.stat().st_size
    archivo.unlink()
    try:
        import mapas
        mapas.sincronizar_indice()
    except Exception:
        pass
    return f"Mapa {archivo.stem} borrado definitivamente; se liberaron {tam / 1e6:.0f} MB."


def reemplazar_texto(ruta: str, viejo: str, nuevo: str) -> str:
    """Cambia un fragmento de un archivo existente sin reescribirlo entero. Guarda copia .bak.

    Args:
        ruta: Ruta relativa del archivo.
        viejo: Fragmento exacto a cambiar. Debe aparecer una sola vez.
        nuevo: Texto que lo reemplaza.
    """
    archivo = jarvis._seguro(ruta)
    if not archivo.is_file():
        return f"No existe: {ruta}"
    texto = archivo.read_text(encoding="utf-8")
    n = texto.count(viejo)
    if n != 1:
        return f"Error: el fragmento aparece {n} veces; debe aparecer exactamente 1."
    shutil.copy2(archivo, archivo.with_name(archivo.name + ".bak"))
    archivo.write_text(texto.replace(viejo, nuevo), encoding="utf-8")
    return f"Archivo modificado: {ruta} (copia en {ruta}.bak)"


BLOQUEADOS = {"sudo", "su", "rm", "rmdir", "dd", "mkfs", "shutdown", "reboot", "bash", "sh", "zsh", "env"}
REGLAS += (
    "Para ejecutar un comando usa ejecutar_comando: solo lo pide y el usuario lo confirma con un botón; "
    "no digas que ya se ejecutó. Un comando por vez, sin pipes ni redirecciones. "
)


def _correr(comando):
    env = {k: v for k, v in os.environ.items() if k != "JARVIS_TOKEN"}
    try:
        r = subprocess.run(shlex.split(comando), cwd=jarvis.BASE, env=env, capture_output=True,
                           text=True, timeout=60, stdin=subprocess.DEVNULL)
    except Exception as e:
        return f"Error: {e}"
    salida = ((r.stdout or "") + (r.stderr or "")).strip()
    return f"Código {r.returncode}\n{salida[:1500]}"


def ejecutar_comando(comando: str) -> str:
    """Pide ejecutar un comando. No lo ejecuta: el usuario debe confirmarlo con un botón.

    Args:
        comando: Comando completo, sin pipes ni redirecciones, por ejemplo "pip --version".
    """
    try:
        partes = shlex.split(comando)
    except ValueError as e:
        return f"Error: {e}"
    if not partes or os.path.basename(partes[0]) in BLOQUEADOS:
        return "Error: ese comando no está permitido."
    id = uuid.uuid4().hex[:8]
    pendientes[id] = ("cmd", comando)
    nuevos.append({"id": id, "ruta": comando, "tipo": "cmd"})
    return "Pendiente: el usuario debe confirmar el comando con el botón."
