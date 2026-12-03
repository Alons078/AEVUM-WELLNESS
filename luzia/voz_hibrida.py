import asyncio, socket, threading, time, logging, re
import edge_tts

log = logging.getLogger("voz")

HOST_EDGE = "speech.platform.bing.com"
ENFRIAR = 20         # segundos que se usa Piper si edge falla pero hay internet
_hasta = 0.0         # hasta cuándo no se intenta edge

VOZ = "es-MX-JorgeNeural"
VOCES = {"es": VOZ, "pt": "pt-BR-AntonioNeural"}  # voz=«pt»: portugués brasileño (la alarma habla en español y portugués)
AVISO_OFF = "Internet caído. Paso a modo local."
AVISO_ON = "Conexión restablecida. Vuelvo a mi voz principal."
ESPERA = 15          # antes 8s: demasiado justo, un tropiezo mandaba todo a Piper
INTENTOS = 2         # reintenta antes de declarar "sin internet"

_lock = threading.Lock()
_online = True
_vigilando = False
_prefijo = ""
con_aviso = False


async def _edge(texto, voz=None):
    audio = b""
    communicate = edge_tts.Communicate(
        texto,
        VOCES.get(voz, VOZ),
        rate="+7%",
        pitch="-10Hz"
    )
    async for c in communicate.stream():
        if c["type"] == "audio":
            audio += c["data"]
    if not audio:
        raise RuntimeError("edge-tts no devolvió audio")
    return audio


def edge(texto, espera=ESPERA, voz=None):
    return asyncio.run(asyncio.wait_for(_edge(texto, voz), espera))


def _vigilar():
    global _online, _prefijo, _vigilando
    while True:
        time.sleep(10)
        try:
            if edge("ok", 8):
                break
        except Exception as e:
            log.info("edge sigue caído: %r", e)
    with _lock:
        _prefijo = AVISO_ON
        _online = True
        _vigilando = False


def _pasar_a_local():
    global _online, _vigilando
    with _lock:
        _online = False
        if not _vigilando:
            _vigilando = True
            threading.Thread(target=_vigilar, daemon=True).start()


def _hay_internet():
    """True si se puede abrir una conexión al servidor de voz de Microsoft."""
    try:
        socket.create_connection((HOST_EDGE, 443), timeout=3).close()
        return True
    except OSError:
        return False


def sintetizar(texto, piper, voz=None):
    global _prefijo, con_aviso, _hasta
    # con_aviso = True también significa "no guardes este audio en caché" (es de Piper o lleva aviso).
    con_aviso = False

    # Texto sin nada pronunciable (solo emojis, "...", etc.): edge-tts no
    # devuelve audio y eso NO significa que no haya internet.
    if not re.search(r"\w", texto):
        con_aviso = True
        return piper(texto)

    if _online and time.time() >= _hasta:
        with _lock:
            pref, _prefijo = _prefijo, ""
        for intento in range(INTENTOS):
            try:
                a = edge(pref + texto, voz=voz)
                con_aviso = bool(pref)
                return a
            except Exception as e:
                log.warning("edge-tts falló (intento %d): %r", intento + 1, e)
                time.sleep(0.4)
        with _lock:
            if pref and not _prefijo:
                _prefijo = pref   # no perder el aviso de "conexión restablecida"
        con_aviso = True
        if _hay_internet():
            # Hay internet: falla el servicio de voz, no la conexión. Sin aviso falso;
            # Piper por unos segundos y luego se vuelve a probar edge.
            log.warning("edge-tts falla pero hay internet; uso Piper %d s sin avisar", ENFRIAR)
            _hasta = time.time() + ENFRIAR
            return piper(texto)
        log.warning("sin conexión a %s; paso a modo local", HOST_EDGE)
        _pasar_a_local()
        return piper(AVISO_OFF + " " + texto)
    con_aviso = True
    return piper(texto)
