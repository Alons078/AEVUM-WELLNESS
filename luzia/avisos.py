"""Avisos previos: lo que Héctor dice ANTES de usar una herramienta lenta ("déjame buscarlo").

No usa el modelo (sería otra espera): elige una frase corta según la herramienta y el perfil.
Las herramientas instantáneas (hora, recordar, rutina...) no llevan aviso.
"""
import random

_BUSCAR = {
    "alonso": ["Déjame buscarlo.", "Un momento, lo busco.", "A ver qué dice internet.", "Voy a buscarlo."],
    "tia": ["Permítame buscarlo, mamita.", "Un momentito, mamita, lo busco.", "Ya se lo busco, mamita."],
}
_GENERICO = {
    "alonso": ["Dame un segundo.", "Déjame ver.", "Un momento, lo reviso.", "Voy con eso."],
    "tia": ["Un momentito, mamita.", "Permítame, mamita.", "Ya lo veo, mamita."],
}

# herramienta -> (categoría, frases propias opcionales por perfil)
TABLA = {
    "buscar_web": ("buscar", None),
    "leer_web": ("propio", {"alonso": ["Déjame leer esa página.", "Voy a echarle un ojo a esa página."],
                            "tia": ["Permítame leer esa página, mamita."]}),
    "clima": ("propio", {"alonso": ["Déjame mirar el cielo.", "Voy a ver cómo está el clima."],
                         "tia": ["Voy a mirar el clima, mamita."]}),
    "buenos_dias": ("generico", None),
    "correos_personas": ("propio", {"alonso": ["Déjame revisar tu correo.", "Voy a ver qué te escribieron."],
                                    "tia": []}),
    "comidas_cerca": ("propio", {"alonso": ["Déjame ver qué hay cerca.", "Voy a buscar dónde comer."],
                                 "tia": ["Voy a ver qué hay cerca, mamita."]}),
    "poner_musica": ("propio", {"alonso": ["Déjame buscar esa música.", "Voy a ponerla en YouTube."],
                                "tia": ["Voy a poner la música, mamita."]}),
    "enviar_whatsapp": ("propio", {"alonso": ["Déjame preparar ese mensaje."], "tia": []}),
    "ver_camara": ("propio", {"alonso": ["Déjame echar un vistazo a la cámara.", "Voy a mirar la cámara."], "tia": []}),
    "adb_ejecutar": ("generico", None),
    "tv_stick_encender": ("generico", None),
    "tv_stick_apagar": ("generico", None),
    "tv_stick_mostrar": ("generico", None),
    "tv_abrir_app": ("propio", {"alonso": ["Voy a abrirla."], "tia": ["Ya se la abro, mamita."]}),
    "avisar": ("generico", None),
    "guardar_referencia": ("propio", {"alonso": ["Voy a sacar la foto.", "Quédate quieto, va la foto."], "tia": []}),
    "crear_mapa": ("propio", {"alonso": ["Voy a descargar ese mapa, tarda un poco.", "Me pongo con el mapa, dame unos minutos."],
                              "tia": []}),
    "guardar_lugar": ("generico", None),
    "musica_control": ("generico", None),
    "resumen_fotos": ("propio", {"alonso": ["Déjame revisar esas fotos."], "tia": []}),
    "ordenar_fotos": ("propio", {"alonso": ["Voy a mirar cómo ordenarlas."], "tia": []}),
}
# Sin aviso a propósito (son instantáneas): hora_actual, estado_rapido, recordar, olvidar, agregar_rutina, ver_rutina,
# quitar_rutina, vigilancia, estado_mapas, listar_mapas, guardar_contacto, responder_recado, ejecutar_comando
# (la confirmación es un botón), borrar_mapa, aplicar_orden, deshacer_orden.

_ultima = {}  # (perfil, categoría) -> última frase dicha: así no se repite la misma dos veces seguidas


def _elegir(pid, clave, frases):
    previa = _ultima.get((pid, clave))
    candidatas = [f for f in frases if f != previa] or list(frases)
    f = random.choice(candidatas)
    _ultima[(pid, clave)] = f
    return f


def frase(herramientas, perfil_id="alonso"):
    """Frase para decir antes de las herramientas de la lista, o "" si ninguna lo necesita.

    Si hay varias herramientas, manda la más específica (búsqueda o aviso propio) sobre las genéricas."""
    pid = "tia" if perfil_id == "tia" else "alonso"
    generica = False
    for nombre in herramientas:
        cat = TABLA.get(nombre)
        if not cat:
            continue
        tipo, propias = cat
        if tipo == "buscar":
            return _elegir(pid, "buscar", _BUSCAR[pid])
        if tipo == "propio":
            frases = (propias or {}).get(pid)
            if frases:
                return _elegir(pid, nombre, frases)
        generica = True  # genérico, o propio sin frases para este perfil
    return _elegir(pid, "generico", _GENERICO[pid]) if generica else ""
