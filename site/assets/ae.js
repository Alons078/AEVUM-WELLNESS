/* Aevum Wellness · reservas y seguimiento.
   Con servidor (assets/config.js presente) las reservas van a la base de datos.
   Sin servidor funciona en modo de prueba y guarda solo en este navegador. */
(function () {
  var CFG = window.AE_CONFIG || null, AE = window.AE = {};
  AE.server = !!CFG;
  AE.API = (CFG && CFG.api) || '';
  AE.WA_NUMBER = (CFG && CFG.wa) || '';
  AE.DEMO = !CFG;
  AE.groups = [['mas', 'Masajes'], ['grasa', 'Reducción de grasa'], ['val', 'Valoración']];
  AE.services = [{"slug": "valoracion", "name": "Valoración corporal", "group": "val"}, {"slug": "masaje-relajante", "name": "Masaje relajante", "group": "mas"}, {"slug": "masaje-descontracturante", "name": "Masaje descontracturante", "group": "mas"}, {"slug": "drenaje-linfatico", "name": "Drenaje linfático", "group": "mas"}, {"slug": "ritual-cuencos", "name": "Ritual con cuencos", "group": "mas"}, {"slug": "cavitacion", "name": "Cavitación", "group": "grasa"}, {"slug": "radiofrecuencia", "name": "Radiofrecuencia", "group": "grasa"}, {"slug": "laser-corporal", "name": "Láser corporal", "group": "grasa"}, {"slug": "maderoterapia", "name": "Maderoterapia", "group": "grasa"}, {"slug": "electroestimulacion", "name": "Electroestimulación", "group": "grasa"}, {"slug": "programa-moldeado", "name": "Programa de moldeado", "group": "grasa"}];
  AE.svc = function (slug) { for (var i = 0; i < AE.services.length; i++) if (AE.services[i].slug === slug) return AE.services[i]; return null; };

  var ALPHA = '23456789ABCDEFGHJKMNPQRSTUVWXYZ';
  AE.newCode = function () {
    var c = window.crypto, s = '', b = new Uint8Array(32);
    while (s.length < 8) { c.getRandomValues(b); for (var i = 0; i < b.length && s.length < 8; i++) if (b[i] < 248) s += ALPHA[b[i] % 31]; }
    return 'AE-' + s.slice(0, 4) + '-' + s.slice(4);
  };
  AE.normalize = function (t) {
    var s = String(t || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
    if (s.indexOf('AE') === 0) s = s.slice(2);
    s = s.slice(0, 8);
    return s.length === 8 ? 'AE-' + s.slice(0, 4) + '-' + s.slice(4) : '';
  };
  AE.iso = function (d) { return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); };
  AE.fmtDate = function (iso) { return new Date(iso + 'T12:00:00').toLocaleDateString('es', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }); };
  AE.slots = function (fecha) {
    var dow = new Date(fecha + 'T12:00:00').getDay(); if (dow === 0) return [];
    var last = dow === 6 ? 14 : 18, out = [];
    for (var h = 9; h <= last; h++) ['00', '30'].forEach(function (m) { if (h === last && m === '30') return; out.push(h + ':' + m); });
    return out;
  };
  AE.waLink = function (text) { return 'https://wa.me/' + (AE.WA_NUMBER || '') + '?text=' + encodeURIComponent(text); };

  var KEY = 'ae.reservas.v1';
  function load() { try { return JSON.parse(localStorage.getItem(KEY) || '{}'); } catch (e) { return {}; } }
  function save(o) { try { localStorage.setItem(KEY, JSON.stringify(o)); } catch (e) {} }
  var DEMO_REC = { 'AE-DEMO-2026': { serv: 'Masaje relajante', hora: '10:30', estado: 'confirmada' } };

  AE.taken = function (fecha) {
    if (AE.server) return fetch(AE.API + '/api/disponibilidad?fecha=' + encodeURIComponent(fecha)).then(function (r) { return r.json(); }).then(function (j) { return j.ocupadas || []; }).catch(function () { return []; });
    var db = load(), out = []; for (var k in db) if (db[k].fecha === fecha && db[k].estado !== 'cancelada') out.push(db[k].hora);
    return Promise.resolve(out);
  };
  AE.create = function (b) { // b: {slug, serv, fecha, hora, nombre, tel, nota}
    if (AE.server) {
      return fetch(AE.API + '/api/reservas', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b) })
        .then(function (r) { return r.json().then(function (j) { if (!r.ok) { var e = new Error(j.error || 'error'); e.status = r.status; throw e; } return j; }); });
    }
    var db = load(), code; do { code = AE.newCode(); } while (db[code]);
    for (var k in db) if (db[k].fecha === b.fecha && db[k].hora === b.hora && db[k].estado !== 'cancelada') { var e = new Error('Ese horario ya fue reservado. Elige otro.'); e.status = 409; return Promise.reject(e); }
    db[code] = { serv: b.serv, fecha: b.fecha, hora: b.hora, estado: 'pendiente' }; // solo lo mínimo
    save(db); return Promise.resolve({ code: code });
  };
  AE.lookup = function (code) { // solo: servicio, fecha, hora, estado
    code = AE.normalize(code) || String(code || '').toUpperCase();
    if (AE.server) return fetch(AE.API + '/api/reservas/' + encodeURIComponent(code)).then(function (r) { if (r.status === 429) throw new Error('limit'); return r.ok ? r.json() : null; });
    var r = load()[code];
    if (!r && AE.DEMO && DEMO_REC[code]) { r = Object.assign({}, DEMO_REC[code]); var d = new Date(); d.setDate(d.getDate() + 3); if (d.getDay() === 0) d.setDate(d.getDate() + 1); r.fecha = AE.iso(d); }
    return Promise.resolve(r ? { serv: r.serv, fecha: r.fecha, hora: r.hora, estado: r.estado } : null);
  };

  function esc(s) { var d = document.createElement('div'); d.textContent = s == null ? '' : s; return d.innerHTML; }
  AE.esc = esc;

  /* ===== Asistente de reserva por pasos ===== */
  AE.wizard = function (root, o) {
    o = o || {};
    var locked = !!o.serv;
    var st = { serv: o.serv || o.pre || '', fecha: '', hora: '', nombre: '', tel: '', nota: '', code: '' };
    var names = locked ? ['Día y hora', 'Tus datos', 'Listo'] : ['Servicio', 'Día y hora', 'Tus datos', 'Listo'];
    var step = (!locked && st.serv) ? 1 : 0, taken = [], busy = false;
    root.classList.add('wz');
    root.innerHTML = '<ol class="wz-bar" aria-label="Progreso de la reserva"></ol><div class="wz-prog" aria-hidden="true"><i></i></div><div class="wz-wrap" aria-live="polite"></div>';
    var bar = root.querySelector('.wz-bar'), prog = root.querySelector('.wz-prog i'), wrap = root.querySelector('.wz-wrap');
    function setBar() {
      bar.innerHTML = names.map(function (n, i) { return '<li class="' + (i < step ? 'done' : i === step ? 'now' : '') + '"' + (i === step ? ' aria-current="step"' : '') + '><span>' + (i < step ? '✓' : i + 1) + '</span><b>' + n + '</b></li>'; }).join('');
      prog.style.width = (step / (names.length - 1) * 100) + '%';
    }
    function pane(html) { wrap.innerHTML = '<div class="wz-pane">' + html + '</div>'; return wrap.firstChild; }
    function nm() { var s = AE.svc(st.serv); return s ? s.name : ''; }
    function go(n) { step = n; setBar(); draw(); if (n > 0) try { root.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); } catch (e) {} }
    function nav(back, next, nextLabel, nextId) {
      return '<div class="wz-nav">' + (back ? '<button type="button" class="btn ghost" data-back>Atrás</button>' : '<span></span>') + '<button type="button" class="btn" id="' + nextId + '" data-next ' + (next ? '' : 'disabled') + '>' + nextLabel + '</button></div>';
    }
    var cur = function () { return names[step]; };

    function draw() {
      var p, k = cur();
      if (k === 'Servicio') {
        var h = '<h3 class="wz-t">¿Qué te gustaría reservar?</h3>';
        AE.groups.forEach(function (g) {
          h += '<p class="wz-g">' + g[1] + '</p><div class="opts">' + AE.services.filter(function (s) { return s.group === g[0]; }).map(function (s) { return '<button type="button" class="opt' + (s.slug === st.serv ? ' on' : '') + '" data-serv="' + s.slug + '">' + s.name + '</button>'; }).join('') + '</div>';
        });
        p = pane(h);
        p.addEventListener('click', function (e) { var b = e.target.closest('[data-serv]'); if (!b) return; st.serv = b.dataset.serv; p.querySelectorAll('.opt').forEach(function (x) { x.classList.toggle('on', x === b); }); setTimeout(function () { go(1); }, 220); });
      } else if (k === 'Día y hora') {
        var min = AE.iso(new Date());
        p = pane('<h3 class="wz-t">Elige tu día y tu hora</h3>' + (nm() ? '<p class="wz-sum">' + esc(nm()) + (locked ? '' : ' · <a href="#" data-change>cambiar</a>') + '</p>' : '') +
          '<div class="field"><label for="wz-fecha">Fecha</label><input id="wz-fecha" type="date" min="' + min + '" value="' + st.fecha + '"></div>' +
          '<p class="wz-g" id="wz-hl">Horas disponibles</p><div class="slots" id="wz-slots"></div><p class="hint" id="wz-msg"></p>' + nav(!locked, st.fecha && st.hora, 'Continuar', 'wz-n1'));
        var f = p.querySelector('#wz-fecha');
        function drawSlots() {
          var box = p.querySelector('#wz-slots'), msg = p.querySelector('#wz-msg');
          if (!st.fecha) { box.innerHTML = ''; msg.textContent = 'Elige primero una fecha.'; return; }
          var all = AE.slots(st.fecha);
          if (!all.length) { box.innerHTML = ''; msg.textContent = 'Los domingos estamos cerrados. Elige otro día.'; return; }
          msg.textContent = '';
          box.innerHTML = all.map(function (s) { var t = taken.indexOf(s) > -1; return '<button type="button" class="slot' + (s === st.hora ? ' on' : '') + '" data-h="' + s + '"' + (t ? ' disabled title="Ocupada"' : '') + '>' + s + '</button>'; }).join('');
          if (all.every(function (s) { return taken.indexOf(s) > -1; })) msg.textContent = 'Ese día está completo. Prueba con otro.';
        }
        function sync() { p.querySelector('#wz-n1').disabled = !(st.fecha && st.hora); }
        f.addEventListener('change', function () { st.fecha = f.value; st.hora = ''; taken = []; drawSlots(); sync(); if (st.fecha) AE.taken(st.fecha).then(function (t) { taken = t; drawSlots(); }); });
        p.addEventListener('click', function (e) {
          var b = e.target.closest('.slot'); if (b && !b.disabled) { st.hora = b.dataset.h; p.querySelectorAll('.slot').forEach(function (x) { x.classList.toggle('on', x === b); }); sync(); }
          if (e.target.closest('[data-change]')) { e.preventDefault(); go(0); }
          if (e.target.closest('[data-back]')) go(0);
          if (e.target.closest('[data-next]') && st.fecha && st.hora) go(step + 1);
        });
        drawSlots(); if (st.fecha) AE.taken(st.fecha).then(function (t) { taken = t; drawSlots(); });
      } else if (k === 'Tus datos') {
        p = pane('<h3 class="wz-t">Casi listo</h3><p class="wz-sum">' + esc(nm()) + ' · ' + esc(AE.fmtDate(st.fecha)) + ' · ' + esc(st.hora) + '</p>' +
          '<div class="wz-grid"><div class="field"><label for="wz-nombre">Nombre</label><input id="wz-nombre" type="text" autocomplete="name" value="' + esc(st.nombre) + '"></div>' +
          '<div class="field"><label for="wz-tel">Teléfono (WhatsApp)</label><input id="wz-tel" type="tel" autocomplete="tel" value="' + esc(st.tel) + '"></div></div>' +
          '<div class="field"><label for="wz-nota">Comentario (opcional)</label><textarea id="wz-nota" rows="2" maxlength="300">' + esc(st.nota) + '</textarea></div>' +
          '<p class="hint err" id="wz-err" role="alert" hidden></p>' + nav(true, true, 'Confirmar reserva', 'wz-n2'));
        p.addEventListener('click', function (e) {
          if (e.target.closest('[data-back]')) { keep(p); go(step - 1); return; }
          if (e.target.closest('[data-next]')) submit(p);
        });
      } else {
        var code = st.code, link = 'seguimiento.html?c=' + encodeURIComponent(code);
        var txt = 'Hola, soy ' + st.nombre + ' (' + st.tel + '). Quisiera reservar ' + nm() + ' el ' + AE.fmtDate(st.fecha) + ' a las ' + st.hora + '.' + (st.nota ? ' Comentario: ' + st.nota + '.' : '') + ' Mi código de reserva es ' + code + '.';
        p = pane('<div class="wz-ok"><span class="wz-check" aria-hidden="true">✓</span><h3 class="wz-t">Reserva recibida</h3></div><p class="wz-sum">' + esc(nm()) + ' · ' + esc(AE.fmtDate(st.fecha)) + ' · ' + esc(st.hora) + '</p>' +
          '<div class="code-box"><small>Tu código de reserva</small><span class="code-val" id="code-val" data-code="' + code + '">' + code.split('').map(function (c, i) { return '<span style="animation-delay:' + (i * 45 + 150) + 'ms">' + c + '</span>'; }).join('') + '</span></div>' +
          '<p class="hint">Guárdalo: con este código ves el estado de tu cita cuando quieras. Para confirmarla, envíanos el mensaje por WhatsApp, ya incluye tu código.</p>' +
          '<div class="row"><a class="btn wa" id="wa-btn" href="' + AE.waLink(txt) + '" target="_blank" rel="noopener">Abrir WhatsApp con mi mensaje</a><button class="btn ghost" type="button" id="copy-code">Copiar código</button><a class="btn ghost" id="track-link" href="' + link + '">Ver mi cita</a></div>' +
          '<p class="hint">' + (AE.WA_NUMBER ? '' : 'Falta configurar el número de WhatsApp del centro: por ahora el botón te deja elegir el contacto. ') + (AE.server ? '' : 'Modo de prueba: esta reserva se guarda solo en este navegador.') + '</p>' +
          '<p><a href="#" data-again class="wz-again">Hacer otra reserva</a></p>');
        p.querySelector('#copy-code').addEventListener('click', function () { var b = this; try { navigator.clipboard.writeText(code).then(function () { b.textContent = 'Copiado'; setTimeout(function () { b.textContent = 'Copiar código'; }, 1800); }, function () {}); } catch (x) {} });
        p.querySelector('[data-again]').addEventListener('click', function (e) { e.preventDefault(); st.fecha = st.hora = st.code = ''; taken = []; go(locked ? 0 : 0); });
      }
    }
    function keep(p) { var g = function (id) { var el = p.querySelector(id); return el ? el.value : ''; }; st.nombre = g('#wz-nombre'); st.tel = g('#wz-tel'); st.nota = g('#wz-nota'); }
    function submit(p) {
      if (busy) return; keep(p);
      var e = p.querySelector('#wz-err'), btn = p.querySelector('#wz-n2'); e.hidden = true;
      if (st.nombre.trim().length < 2 || st.tel.replace(/\D/g, '').length < 8) { e.textContent = 'Escribe tu nombre y un teléfono válido.'; e.hidden = false; return; }
      busy = true; btn.disabled = true; btn.textContent = 'Guardando…';
      AE.create({ slug: st.serv, serv: nm(), fecha: st.fecha, hora: st.hora, nombre: st.nombre.trim(), tel: st.tel.trim(), nota: st.nota.trim() }).then(function (r) {
        busy = false; st.code = r.code; go(step + 1);
      }).catch(function (x) {
        busy = false; btn.disabled = false; btn.textContent = 'Confirmar reserva';
        if (x.status === 409) { st.hora = ''; taken = []; go(step - 1); setTimeout(function () { var m = root.querySelector('#wz-msg'); if (m) m.textContent = 'Ese horario acaba de ser reservado. Elige otro.'; }, 50); return; }
        e.textContent = x.status ? x.message : 'No pudimos guardar tu reserva. Revisa tu conexión e inténtalo de nuevo.'; e.hidden = false;
      });
    }
    setBar(); draw();
  };

  /* Los videos se muestran solo si el archivo existe */
  document.addEventListener('loadeddata', function (e) { if (e.target && e.target.tagName === 'VIDEO') e.target.classList.add('ok'); }, true);
})();
