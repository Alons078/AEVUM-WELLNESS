# LuzIA (Héctor adaptado a Aevum Wellness)

Variables (además de las de Héctor: JARVIS_HOST, JARVIS_WA_URL, JARVIS_WA_SESSION...):
    LUZIA_TOKEN=<clave del perfil de la dueña>
    LUZIA_WEB_URL=https://<tu-sitio>.onrender.com    LUZIA_WEB_TOKEN=<ADMIN_TOKEN de la web>
    LUZIA_NTFY_TOPIC=<topic ntfy para temporizadores>   LUZIA_NOMBRE_DUENA=<cómo se le dice>
    LUZIA_WA_PAIS=51   LUZIA_DB=~/luzia_datos/luzia.db   LUZIA_DIAS_EVOLUCION=14

Perfil "duena": solo herramientas de agenda, música, memoria y búsqueda (agenda.py). Perfil "alonso" = técnico.
Los WhatsApp a pacientes salen en lote y solo tras el botón Sí/No.
Desplegar la web actualizada (app.py): añade ?hasta= en /api/admin/reservas y "libres" en /api/disponibilidad.
