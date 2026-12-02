# Aevum Wellness: sitio + servidor de reservas

Probar en tu computadora:
    pip install -r requirements.txt
    ADMIN_TOKEN=tuclave WA_NUMBER=51999888777 python app.py     # http://localhost:5000
(sin DATABASE_URL usa un archivo ae.db; en Render usa Postgres)

Publicar en Render: sube esta carpeta a un repositorio de GitHub, en Render elige New > Blueprint y apunta al repo.
Después, en el servicio, completa WA_NUMBER (WhatsApp del centro, solo dígitos con país). ADMIN_TOKEN lo genera Render:
es la clave para /agenda.html, donde la dueña confirma o cancela reservas.

Fotos y videos: carpeta site/assets/ (ver site/assets/img/LEEME.txt).
