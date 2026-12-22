"use strict";

(() => {
  const GUARDADA = "operacion";
  const PERSONA = /^[\p{L}\p{N}_.@+-]{1,120}$/u;
  const PIXEL = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  const NOMBRES = { automatico: "Proceso automático", radicar: "Radicar", mover: "Mover correos" };
  const MOTIVO = "Cambio desde la pantalla de operación";
  const RECHAZOS = {
    caso_inexistente: "El caso no existe.",
    ya_radicado_en_el_gestor: "Este caso ya está radicado en el gestor documental.",
    gestor_sin_confirmar: "No se pudo confirmar en el gestor documental si ya está radicado. Intente de nuevo en unos minutos.",
    falta_tipo_solicitud: "Elija el tipo de solicitud de Medicina Laboral para radicarlo.",
    tipo_solicitud_desconocido: "Ese tipo de solicitud no existe en el catálogo.",
    tramite_sin_radicacion_sgdea: "El gestor documental no tiene servicio de radicación para ese trámite: elija un tipo de solicitud de Medicina Laboral.",
  };
  const FUERA = "Esta acción no está disponible en esta pantalla.";
  const MENSAJES = {
    clave: "La clave de acceso no es válida.",
    persona: "Ese usuario no está autorizado para esta clave.",
    espera: "Demasiados intentos. Espere un minuto y vuelva a intentar.",
  };
  const corregido = new Map();
  let sesion = null, ultima = {};
  try { sesion = JSON.parse(sessionStorage.getItem(GUARDADA) || "null"); } catch (e) { sesion = null; }

  const operacion = window.operacion = { permisos: [], consultas: [], permite: p => operacion.permisos.includes(p), api, fuente, salir, PIXEL };

  function salir() {
    sessionStorage.removeItem(GUARDADA);
    sesion = null;
    location.replace("/operacion");
  }

  async function pedir(ruta, opciones = {}) {
    const r = await fetch(ruta, { ...opciones, credentials: "omit", cache: "no-store", headers: {
      ...opciones.headers, Authorization: `Bearer ${sesion.clave}`, "X-Persona": sesion.persona } });
    if (r.status === 401) { salir(); throw new Error("respuesta 401"); }
    if (r.status === 429) espera(r.clone());
    return r;
  }
  let esperaAvisada = 0;
  async function espera(r) {
    if (Date.now() - esperaAvisada < 30000 || typeof avisar !== "function") return;
    esperaAvisada = Date.now();
    let detalle = "";
    try { detalle = (await r.json()).detail; } catch (e) { detalle = ""; }
    avisar("Espere un momento", typeof detalle === "string" && detalle ? detalle : "Demasiadas peticiones, intente en un momento.");
  }
  function texto(detalle) {
    if (Array.isArray(detalle)) return `Revise los datos: ${detalle.map(d => d.texto || d.motivo || "").filter(Boolean).join(". ")}`;
    if (typeof detalle !== "string") return "";
    if (RECHAZOS[detalle]) return RECHAZOS[detalle];
    if (detalle.startsWith("faltan_datos")) return "Faltan datos obligatorios: complételos para radicar.";
    if (detalle.startsWith("estado_")) return "El caso ya no se puede cambiar en su estado actual.";
    return detalle;
  }
  async function json(ruta, opciones = {}) {
    const r = await pedir(ruta, opciones);
    if (r.ok) return r.json();
    let detalle = "";
    try { detalle = (await r.json()).detail; } catch (e) { detalle = ""; }
    if (r.status === 403) throw new Error("Su clave no permite esta acción.");
    throw new Error([409, 422].includes(r.status) && texto(detalle) ? texto(detalle) : `respuesta ${r.status}`);
  }
  const enviar = (ruta, cuerpo, metodo = "POST") => json(ruta, { method: metodo, headers: { "Content-Type": "application/json" }, body: JSON.stringify(cuerpo) });
  const caso = id => `/v1/casos/${encodeURIComponent(id)}`;

  async function llaves() {
    const v = await json("/v1/interruptores"), puede = operacion.permite("interruptores");
    return Object.fromEntries(Object.entries(NOMBRES).filter(([k]) => k in v).map(([k, nombre]) => [k, {
      nombre, activa: !!v[k], bloqueada: !puede, impedimento: puede ? null : "Su clave no permite cambiar los interruptores" }]));
  }
  async function replica(cual, g) {
    if (!operacion.consultas.includes(cual)) return null;
    let r;
    try { r = await pedir(`/v1/replica/${cual}`); } catch (e) { return null; }
    if (!r.ok) return null;
    const x = await r.json(), res = x.resultado || {};
    const base = { cargando: !!x.cargando, al_dia: !!x.resultado, error: x.error ? "No se pudo consultar el gestor documental." : null };
    if (cual === "formulario_web") return { ...base, dias: res.dias || 0, lista: res.lista || [] };
    return { ...base, lista: (g.pqrd || []).filter(m => !m.radicado && !m.cerrado) };
  }
  const correcciones = id => Object.fromEntries(Object.entries((corregido.get(id) || {}).campos || {}).map(([k, v]) => [k, v.valor || null]));
  async function vista(id) {
    const v = await json(`${caso(id)}/vista`), lectura = (v.mensaje || {}).vista || null, propio = corregido.get(id);
    if (propio && (propio.lectura !== lectura || ["radicado", "cerrado"].includes((v.radicacion || {}).estado))) corregido.delete(id);
    if (!corregido.has(id)) corregido.set(id, { lectura, campos: {} });
    v.ediciones = { ...corregido.get(id).campos };
    return v;
  }
  async function corregir(id, { campo, valor }) {
    if (!corregido.has(id)) await vista(id);
    const { campos } = corregido.get(id);
    let aviso = null;
    if (valor === null) delete campos[campo];
    else if (!String(valor).trim()) campos[campo] = { valor: "", mostrar: "" };
    else {
      const r = await enviar(`${caso(id)}/correcciones/validar`, { campo, valor: String(valor), correcciones: correcciones(id) });
      aviso = r.aviso;
      if (r.igual_al_sugerido) delete campos[campo];
      else campos[campo] = { valor: r.valor, mostrar: r.mostrar };
    }
    return { campo, aviso, ediciones: { ...campos } };
  }
  async function reprocesar(id, visto) {
    let despues = visto && visto !== id ? visto : null;
    if (!despues) {
      const t = (await json(caso(id))).trabajo;
      despues = t && !["en_turno", "en_proceso"].includes(t.estado) ? t.trabajo : null;
    }
    await enviar(`${caso(id)}/reprocesar`, { despues_de: despues });
    return { corrida: id };
  }

  async function api(ruta, opciones = {}) {
    const u = new URL(ruta, location.origin), p = u.pathname.split("/").filter(Boolean).map(decodeURIComponent), q = u.searchParams;
    const metodo = opciones.method || "GET";
    if (p[1] === "estado") {
      const g = await json(`/v1/pantalla/bandeja?cantidad=${encodeURIComponent(q.get("cantidad") || "50")}&buscar=${encodeURIComponent(q.get("buscar") || "")}`);
      g.llaves = await llaves();
      g.reclasificaciones = await replica("reclasificaciones", g);
      g.formulario_web = await replica("formulario_web", g);
      ultima = g;
      return g;
    }
    if (p[1] === "llaves" && metodo === "GET") return llaves();
    if (p[1] === "llaves") {
      await enviar(`/v1/interruptores/${encodeURIComponent(p[2])}`, { activo: q.get("activa") === "si", motivo: MOTIVO }, "PUT");
      return llaves();
    }
    if (p[1] === "ajustes") {
      const valor = k => Number(q.get(k)) / 100;
      return enviar("/v1/ajustes", { automatico: valor("automatico"), dato: valor("dato"), motivo: MOTIVO }, "PUT");
    }
    if (p[1] === "reintentar") {
      await enviar(`/v1/replica/${encodeURIComponent(p[2])}/reintentar`, {});
      return replica(p[2], ultima);
    }
    if (p[1] === "procesar") {
      const id = p.slice(2).join("/");
      if (id.startsWith("correo:")) { await enviar("/v1/correos/procesar", { correo: id.slice(7) }); return { corrida: null }; }
      return reprocesar(id, q.get("despues_de"));
    }
    if (p[1] === "corridas") {
      const id = p[2], accion = p[3];
      if (!accion) return vista(id);
      if (accion === "campo") return corregir(id, JSON.parse(opciones.body));
      if (accion === "radicar") { await enviar(`${caso(id)}/radicar`, { correcciones: correcciones(id), tipo_solicitud: q.get("tipo_solicitud") || null }); return (await vista(id)).radicacion; }
      if (accion === "cerrar") {
        await enviar(`${caso(id)}/cerrar-sin-radicar`, { motivo: "No corresponde a Medicina Laboral", categoria: q.get("categoria") || null });
        return (await vista(id)).radicacion;
      }
      if (accion === "cita") return { estado: "no_ubicada", textos: {} };
      if (accion === "opciones") return enviar(`${caso(id)}/correcciones/opciones`, { campo: q.get("campo"), correcciones: correcciones(id) });
    }
    throw new Error(FUERA);
  }

  function fuente(ruta) {
    const id = decodeURIComponent(ruta.split("/")[3]), oyentes = {}, control = new AbortController();
    const f = { onmessage: null, addEventListener: (tipo, hacer) => { (oyentes[tipo] = oyentes[tipo] || []).push(hacer); }, close: () => control.abort() };
    const avisar = (tipo, data) => { if (tipo === "message") { if (f.onmessage) f.onmessage({ data }); } else (oyentes[tipo] || []).forEach(h => h({ data })); };
    (async () => {
      try {
        const r = await pedir(`${caso(id)}/avance`, { signal: control.signal });
        if (!r.ok) throw new Error(`respuesta ${r.status}`);
        const lector = r.body.pipeThrough(new TextDecoderStream()).getReader();
        let resto = "";
        for (;;) {
          const { value, done } = await lector.read();
          if (done) break;
          resto += value;
          let corte;
          while ((corte = resto.indexOf("\n\n")) >= 0) {
            const bloque = resto.slice(0, corte);
            resto = resto.slice(corte + 2);
            let tipo = "message";
            const datos = [];
            for (const linea of bloque.split("\n")) {
              if (linea.startsWith("event: ")) tipo = linea.slice(7);
              else if (linea.startsWith("data: ")) datos.push(linea.slice(6));
            }
            if (datos.length) avisar(tipo, datos.join("\n"));
          }
        }
      } catch (e) { if (control.signal.aborted) return; }
      if (!control.signal.aborted) avisar("fin", "{}");
    })();
    return f;
  }

  const imagenes = new Map();
  async function cargarImagen(img) {
    const ruta = img.dataset.ruta;
    img.removeAttribute("data-ruta");
    if (imagenes.has(ruta)) { img.src = imagenes.get(ruta); return; }
    const u = new URL(ruta, location.origin), p = u.pathname.split("/").filter(Boolean);
    const archivo = p[3] === "pagina" ? `${(u.searchParams.get("documento") || "").replace(/:/g, "_")}-${u.searchParams.get("numero")}.png` : p[4];
    try {
      const r = await pedir(`${caso(decodeURIComponent(p[2]))}/imagenes/${encodeURIComponent(archivo)}`);
      if (r.status === 429) return;
      if (r.status !== 200) throw new Error(`respuesta ${r.status}`);
      const datos = await new Promise((listo, falla) => {
        const lector = new FileReader();
        lector.onload = () => listo(lector.result);
        lector.onerror = falla;
        r.blob().then(b => lector.readAsDataURL(b), falla);
      });
      imagenes.set(ruta, datos);
      while (imagenes.size > 80) imagenes.delete(imagenes.keys().next().value);
      img.src = datos;
    } catch (e) { img.dispatchEvent(new Event("error")); }
  }
  function buscarImagenes(raiz) {
    if (raiz.matches && raiz.matches("img[data-ruta]")) cargarImagen(raiz);
    if (raiz.querySelectorAll) raiz.querySelectorAll("img[data-ruta]").forEach(cargarImagen);
  }

  function ingreso(error = "") {
    const app = document.getElementById("app");
    app.innerHTML = `<section class="tarjeta ingreso-op" aria-labelledby="ingreso-titulo">
      <h1 id="ingreso-titulo">Entrar</h1>
      <p class="nota">Escriba la clave de acceso que le entregaron y su usuario. La clave se olvida al cerrar la pestaña.</p>
      <label class="ingreso-op__campo"><span>Clave de acceso</span><input id="ingreso-clave" class="ingreso-op__entrada" type="password" autocomplete="off" spellcheck="false"></label>
      <label class="ingreso-op__campo"><span>Su usuario</span><input id="ingreso-persona" class="ingreso-op__entrada" type="text" autocomplete="username" spellcheck="false" placeholder="nombre.apellido"></label>
      <div class="aviso aviso--alerta" id="ingreso-error" ${error ? "" : "hidden"}></div>
      <div class="ingreso-op__botones"><button type="button" class="boton boton--primario" id="ingreso-entrar">Entrar</button></div></section>`;
    const aviso = document.getElementById("ingreso-error"), boton = document.getElementById("ingreso-entrar");
    aviso.textContent = error;
    const entrar = async () => {
      const clave = document.getElementById("ingreso-clave").value.trim();
      const persona = document.getElementById("ingreso-persona").value.trim().replace(/\s+/g, ".");
      const fallar = t => { aviso.textContent = t; aviso.hidden = false; boton.disabled = false; };
      if (!clave) return fallar("Escriba la clave de acceso.");
      if (!PERSONA.test(persona) || [...persona].some(c => c.codePointAt(0) > 255)) return fallar("Escriba su usuario con letras, números o . @ + - _");
      boton.disabled = true;
      sesion = { clave, persona };
      try {
        await abrir();
        sessionStorage.setItem(GUARDADA, JSON.stringify(sesion));
      } catch (e) {
        sesion = null;
        fallar(MENSAJES[e.message] || "No se pudo entrar. Intente de nuevo.");
      }
    };
    boton.addEventListener("click", entrar);
    app.querySelectorAll(".ingreso-op__entrada").forEach(x => x.addEventListener("keydown", e => { if (e.key === "Enter") entrar(); }));
    document.getElementById("ingreso-clave").focus();
  }

  async function abrir() {
    const r = await fetch("/v1/sesion", { credentials: "omit", cache: "no-store", headers: { Authorization: `Bearer ${sesion.clave}`, "X-Persona": sesion.persona } });
    if (r.status === 401) throw new Error("clave");
    if (r.status === 403) throw new Error("persona");
    if (r.status === 429) throw new Error("espera");
    if (!r.ok) throw new Error(`respuesta ${r.status}`);
    const s = await r.json();
    operacion.permisos = s.permisos || [];
    operacion.consultas = s.consultas || [];
    if (!operacion.permite("casos.leer")) throw new Error("clave");
    document.getElementById("sesion-persona").textContent = sesion.persona;
    document.getElementById("sesion").hidden = false;
    document.body.classList.add("operacion");
    iniciar();
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("salir").addEventListener("click", salir);
    new MutationObserver(cambios => cambios.forEach(c => c.addedNodes.forEach(buscarImagenes))).observe(document.body, { childList: true, subtree: true });
    if (!sesion) { ingreso(); return; }
    abrir().catch(e => { sesion = null; sessionStorage.removeItem(GUARDADA); ingreso(MENSAJES[e.message] || ""); });
  });
})();
