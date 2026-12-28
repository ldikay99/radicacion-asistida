"use strict";

const estado = { general: null, corridas: {}, sondeos: {}, seleccion: {}, docs: {}, cargandoDespues: {}, lector: null, tipoSolicitud: {} };
const app = document.getElementById("app");
const navPasos = document.getElementById("pasos");
const REFRESCO_BANDEJA_MS = 5000;

const SVG = {
  correo: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
  clip: '<path d="M20.5 11.5 12 20a5 5 0 0 1-7-7l8.5-8.5a3.5 3.5 0 0 1 5 5L10 18a2 2 0 0 1-3-3l7.5-7.5"/>',
  escudo: '<path d="M12 3 4.5 6v5.5c0 4.6 3.2 8.4 7.5 9.5 4.3-1.1 7.5-4.9 7.5-9.5V6z"/><path d="m9 12 2.2 2.2L15.5 10"/>',
  documento: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h4"/>',
  ampliar: '<path d="M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7"/>',
  atras: '<path d="m15 6-6 6 6 6"/>',
  adelante: '<path d="m9 6 6 6-6 6"/>',
  marcador: '<path d="M12 21s-6.5-6-6.5-11a6.5 6.5 0 0 1 13 0c0 5-6.5 11-6.5 11z"/><circle cx="12" cy="10" r="2.3"/>',
  lupa: '<circle cx="11" cy="11" r="6"/><path d="m20 20-4.2-4.2"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  alerta: '<path d="M12 4 2.8 19.5h18.4z"/><path d="M12 10v4.2M12 17v.01"/>',
  cruz: '<path d="M7 7l10 10M17 7 7 17"/>',
  persona: '<circle cx="12" cy="8" r="3.8"/><path d="M4.5 20.5c1.4-3.8 4.2-5.6 7.5-5.6s6.1 1.8 7.5 5.6"/>',
  regla: '<circle cx="6" cy="6" r="2.2"/><circle cx="6" cy="18" r="2.2"/><circle cx="18" cy="12" r="2.2"/><path d="M8.2 6.6 15.9 11M8.2 17.4l7.7-4.4"/>',
  base: '<ellipse cx="12" cy="6" rx="7" ry="2.8"/><path d="M5 6v12c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8V6M5 12c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8"/>',
  edificio: '<path d="M3 21h18M5 21V10l7-5 7 5v11M9.5 21v-5.5h5V21"/>',
  comillas: '<path d="M6 7h4.5v4.5c0 3-1.5 5-4.5 6M13.5 7H18v4.5c0 3-1.5 5-4.5 6"/>',
  flecha: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  izquierda: '<path d="M19 12H5M11 6l-6 6 6 6"/>',
  reloj: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  chispa: '<path d="M12 3.5 13.8 9 19.5 10.8 13.8 12.6 12 18.5 10.2 12.6 4.5 10.8 10.2 9z"/><path d="M19 3.5v3M17.5 5h3"/>',
  formulario: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',
  abajo: '<path d="m6 9 6 6 6-6"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 7.8v.01"/>',
  pausa: '<rect x="7" y="5" width="3.5" height="14" rx="1"/><rect x="13.5" y="5" width="3.5" height="14" rx="1"/>',
  bandeja: '<path d="M3 13.5h5l2 3h4l2-3h5"/><path d="M5.5 5h13l2.5 8.5V19H3v-5.5z"/>',
  firma: '<path d="M3 16.5c3-1 4-8 6-8s0 8 3 8 3-4 5-4 2 2 4 2"/><path d="M3 20.5h18"/>',
  enviar: '<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>',
  archivar: '<rect x="3" y="4" width="18" height="4.5" rx="1"/><path d="M5 8.5V19a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8.5M10 12.5h4"/>',
};
function icono(nombre, clase = "i") {
  return `<svg class="${clase}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${SVG[nombre] || ""}</svg>`;
}
const ICONO_ESTADO = { leido: "comillas", formulario: "formulario", prellenado: "formulario", canal: "correo", clasificado: "chispa", institucional: "base",
  registro: "edificio", confirmado: "check", registro_publico: "edificio", deducido: "regla", revisar: "alerta", falta: "cruz" };
function chipEstado(e) {
  if (!e || !e.codigo) return "";
  return `<span class="estado estado--${esc(e.nivel)}">${icono(ICONO_ESTADO[e.codigo] || "info")}${esc(e.rotulo)}</span>`;
}

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const ESTE = { $: "este" }, VALOR = { $: "valor" }, EVENTO = { $: "evento" };
function al(evento, accion, ...datos) { return `data-al-${evento}="${esc(JSON.stringify([accion, ...datos]))}"`; }
function copiar(texto, boton) { navigator.clipboard.writeText(texto); boton.textContent = "Copiado"; }
function soltarConEnter(e, campo) { if (e.key === "Enter") campo.blur(); }
function pct(v) { return v == null ? "—" : `${Math.round(v * 100)} %`; }
function metas(c) {
  const q = ((c && c.resultado && c.resultado.presentacion) || {}).porcentajes || {}, a = (estado.general || {}).ajustes || {};
  return { caso: q.umbral ?? a.automatico, dato: q.minimo ?? a.dato };
}
function anillo(v, texto, clase = "", meta = metas().caso) {
  const largo = 2 * Math.PI * 42, parte = Math.max(0, Math.min(1, v || 0));
  return `<svg class="anillo ${clase} ${v == null ? "anillo--sin" : v >= meta ? "anillo--ok" : ""}" viewBox="0 0 100 100" role="img" aria-label="${esc(texto)}: ${v == null ? "sin calcular" : pct(v)}">
    <circle class="anillo__fondo" cx="50" cy="50" r="42"/><circle class="anillo__valor" cx="50" cy="50" r="42" stroke-dasharray="${largo.toFixed(1)}" stroke-dashoffset="${(largo * (1 - parte)).toFixed(1)}"/>
    <text x="50" y="51" text-anchor="middle" dominant-baseline="middle">${v == null ? "—" : `${Math.round(v * 100)}<tspan class="anillo__signo">%</tspan>`}</text></svg>`;
}
function indicadores(c) {
  const p = (c.resultado && c.resultado.presentacion) || {}, q = p.porcentajes, l = p.lectura || {}, d = p.datos || {};
  if (!q) return "";
  const uno = (v, nombre, detalle) => `<div class="indicador">${anillo(v, nombre, "", metas(c).caso)}<div><b>${nombre}</b><span class="nota">${detalle}</span></div></div>`;
  return `<div class="indicadores">
    ${uno(q.datos, "Datos listos", `${Math.max(0, d.total - d.atencion)} de ${d.total}`)}
    ${uno(q.tramite, "Trámite y tipo de solicitud", iaDePrueba(c) ? "Prueba" : "Según el texto y casos parecidos")}
    ${uno(q.lectura, "Lectura", !l.paginas ? "Solo el mensaje" : `${pags(l.paginas)}${l.imagen ? `, ${l.imagen} ${l.imagen === 1 ? "escaneada" : "escaneadas"}` : ""}`)}
    ${uno(q.caso, "Seguridad del caso", q.caso == null ? "Falta completar datos" : `Meta ${pct(q.umbral)}`)}</div>`;
}
function iaDePrueba(c) { return !!(c && c.resultado && c.resultado.ia && c.resultado.ia.real === false); }
function pags(n) { return plural(n, "pág.", "págs."); }
function plural(n, uno, varios) { return `${n} ${n === 1 ? uno : (varios || uno + "s")}`; }
const SESION = (document.querySelector('meta[name="sesion"]') || {}).content;
const permite = p => !window.operacion || window.operacion.permite(p);
const SIN_PERMISO = "Su clave no permite esta acción";
function img(ruta) { return window.operacion ? `src="${window.operacion.PIXEL}" data-ruta="${esc(ruta)}"` : `src="${ruta}"`; }
async function api(ruta, opciones = {}) {
  if (window.operacion) return window.operacion.api(ruta, opciones);
  const r = await fetch(ruta, { ...opciones, headers: { ...opciones.headers, "X-Sesion": SESION } });
  if (r.status === 403 && opciones.method === "POST" && Date.now() - Number(sessionStorage.getItem("recarga") || 0) > 10000) {
    sessionStorage.setItem("recarga", Date.now());   // el servidor se reinició: la página trae la sesión nueva
    location.reload();
  }
  if (!r.ok) throw new Error([409, 422].includes(r.status) ? (await r.json()).error : `respuesta ${r.status}`);
  return r.json();
}
function fecha(texto, conAnio = true) {
  const d = new Date(texto);
  if (!texto || isNaN(d)) return esc(texto || "");
  const dia = d.toLocaleDateString("es-CO", { day: "numeric", month: "short", ...(conAnio ? { year: "numeric" } : {}) });
  return `${dia}, ${d.toLocaleTimeString("es-CO", { hour: "2-digit", minute: "2-digit" }).replace(/\s/g, "\u00a0")}`;
}
function iniciales(nombre) {
  const p = String(nombre || "?").replace(/[^\p{L}\s]/gu, " ").trim().split(/\s+/).filter(Boolean);
  return esc(((p[0] || "?")[0] + (p.length > 1 ? p[p.length - 1][0] : "")).toUpperCase());
}
function tipoAdjunto(tipo) {
  const t = tipo || "";
  if (t.toLowerCase().includes("pdf")) return `<span class="adjunto__tipo">PDF</span>`;
  if (t.startsWith("image/") || t.startsWith("Imagen")) {
    const sub = t.startsWith("image/") ? t.split("/")[1] : t.split(" ").pop();
    return `<span class="adjunto__tipo adjunto__tipo--img">${esc((sub || "IMG").toUpperCase().replace("JPEG", "JPG"))}</span>`;
  }
  const otro = [[/zip|7z|rar|comprimid/i, "ZIP"], [/rfc822|outlook|correo/i, "EML"], [/sheet|excel/i, "XLS"], [/presentation|powerpoint/i, "PPT"], [/^text\/|^texto/i, "TXT"]].find(([patron]) => patron.test(t));
  return `<span class="adjunto__tipo adjunto__tipo--img">${otro ? otro[1] : "DOC"}</span>`;
}
function adjuntoAbre(c, nombre, tipo, peso) {
  const d = documentosDe(c).find(x => x.anexo && x.nombre === nombre);
  return d ? `<button type="button" class="adjunto-abre" title="Abrir ${esc(nombre)}" ${al("click", "abrirVisor", c.id, d.id, 1)}>${adjunto(nombre, tipo, peso)}</button>` : adjunto(nombre, tipo, peso);
}
function adjunto(nombre, tipo, peso) {
  return `<span class="adjunto">${tipoAdjunto(tipo)}<span class="adjunto__nombre">${esc(nombre)}</span><span class="adjunto__peso">${esc(peso)}</span></span>`;
}
function cifra(icon, nombre, valor, pie = "", nivel = "", texto = false) {
  return `<div class="cifra aparece ${nivel ? "cifra--" + nivel : ""}"><div class="cifra__icono">${icono(icon)}</div>
    <div class="cifra__texto"><span class="cifra__nombre">${esc(nombre)}</span><span class="cifra__valor ${texto ? "cifra__valor--texto" : ""}">${valor}</span>
    ${pie ? `<span class="cifra__pie">${pie}</span>` : ""}</div></div>`;
}
function botonPaso(id, vista, texto) {
  return `<button class="boton boton--primario boton--chico" ${al("click", "ir", `#/caso/${id}/${vista}`)}>${texto} ${icono("flecha")}</button>`;
}
function barraCategorias(categorias, conLeyenda = true) {
  const total = categorias.reduce((n, c) => n + c.cantidad, 0) || 1;
  return `<div class="segmentos" role="img" aria-label="${esc(categorias.map(c => `${c.cantidad} ${c.rotulo.toLowerCase()}`).join(", "))}">
      ${categorias.map((c, i) => `<span class="seg--${esc(c.nivel)}" title="${esc(c.cantidad)} ${esc(c.rotulo.toLowerCase())}" style="width:${(100 * c.cantidad / total).toFixed(2)}%;animation-delay:${i * 0.08}s"></span>`).join("")}</div>
    <div class="leyenda" ${conLeyenda ? "" : "hidden"}>${categorias.map(c => `<span><i class="seg--${esc(c.nivel)}"></i><b>${esc(c.cantidad)}</b> ${esc(c.rotulo.toLowerCase())}</span>`).join("")}</div>`;
}

function marcarPosiciones(texto, info) {
  texto = String(texto || "");
  if (!info || (!(info.valor || []).length && !(info.cita || []).length)) return esc(texto);
  const clase = new Array(texto.length).fill(0);
  for (const [a, b] of info.cita || []) for (let k = a; k < b && k < texto.length; k++) clase[k] = Math.max(clase[k], 1);
  for (const [a, b] of info.valor || []) for (let k = a; k < b && k < texto.length; k++) clase[k] = 2;
  let html = "", k = 0, primera = true;
  while (k < texto.length) {
    let j = k;
    while (j < texto.length && clase[j] === clase[k]) j++;
    const trozo = esc(texto.slice(k, j));
    if (clase[k] === 2) { html += `<mark class="marca-valor"${primera ? ' id="cita-marcada"' : ""}>${trozo}</mark>`; primera = false; }
    else if (clase[k] === 1) html += `<mark class="marca-cita">${trozo}</mark>`;
    else html += trozo;
    k = j;
  }
  return html;
}
function ir(ruta) { location.hash = ruta; }
window.addEventListener("hashchange", pintar);

async function iniciar() {
  app.innerHTML = `<div class="tarjeta"><span class="cargando">Cargando la bandeja…</span></div>`;
  try { estado.general = await api(rutaEstado()); }
  catch (e) {
    app.innerHTML = `<div class="tarjeta estado-lista"><span>No se pudo cargar la bandeja.</span><button class="boton boton--secundario boton--chico" ${al("click", "iniciar")}>Reintentar</button></div>`;
    return;
  }
  document.getElementById("modo-ia").textContent = estado.general.ia.rotulo;
  pintarLlaves(estado.general.llaves);
  document.getElementById("ajustes").hidden = !!(window.operacion && !operacion.permite("interruptores"));
  pintar();
  setInterval(() => refrescarBandeja(), REFRESCO_BANDEJA_MS);
  setInterval(() => { const a = (estado.general || {}).automatico; if (a && a.activo) refrescarBandeja(); }, 1500);
  setInterval(refrescarLlaves, 2000);
}

const LLAVES = {
  automatico: ["Encender «Proceso automático»", "La IA analiza los correos por procesar y los que vayan llegando. Nada se radica ni se mueve solo."],
  radicar: ["Encender «Radicar»", "El botón Radicar crea radicados reales. Cada caso lo confirma una Persona."],
  mover: ["Encender «Mover correos»", () => `Al radicar, el correo pasa a «${((estado.general.buzon || {}).destino || {}).nombre || ""}».`],
};
async function refrescarLlaves() {
  try { pintarLlaves(await api("/api/llaves")); } catch (e) { /* se reintenta en el siguiente ciclo */ }
}
function pintarLlaves(llaves) {
  const antes = JSON.stringify(estado.llaves);
  estado.llaves = llaves;
  if (!llaves || !(estado.general.buzon || estado.general.operacion || llaves.radicar.activa || llaves.mover.activa) || JSON.stringify(llaves) === antes) return;
  document.getElementById("llaves").innerHTML = Object.entries(llaves).map(([k, l]) =>
    `<button class="llave ${l.activa ? "llave--activa" : ""}" role="switch" aria-checked="${l.activa}" ${l.bloqueada ? "disabled" : al("click", "tocarLlave", k)} title="${esc(l.impedimento || (l.activa ? "Encendido: toque para apagar" : "Apagado: toque para encender"))}">
      <span class="llave__riel"></span>${esc(l.nombre)}</button>`).join("");
  document.body.classList.toggle("flujo-real", llaves.radicar.activa || llaves.mover.activa);
  if (antes && vistaDe(location.hash.split("/")[2]) === "decision") pintar();
}
function tocarLlave(k) {
  const l = estado.llaves[k];
  if (l.activa) return ponerLlave(k, false);
  if (l.impedimento) return avisar("No se puede encender todavía", l.impedimento);
  const [titulo, texto] = LLAVES[k];
  preguntar(titulo, typeof texto === "function" ? texto() : texto, "Encender", () => ponerLlave(k, true));
}
async function ponerLlave(k, activa) {
  try { pintarLlaves(await api(`/api/llaves/${k}?activa=${activa ? "si" : "no"}`, { method: "POST" })); refrescarBandeja(true); } catch (e) { avisar("No se pudo cambiar", e.message); }
}
const AJUSTES = { automatico: ["Radicar solo desde", "Caso completo"], dato: ["Mínimo por dato", "Si baja de aquí, lo revisa una persona"] };
function abrirAjustes() {
  const a = estado.general.ajustes, modal = document.getElementById("modal");
  modal.innerHTML = `<div class="aviso-modal__caja ajustes" role="dialog" aria-modal="true" aria-label="Ajustes"><h2>Ajustes</h2>
    ${Object.entries(AJUSTES).map(([k, [nombre, nota]]) => `<div class="ajuste"><label for="ajuste-${k}"><b>${nombre}</b><span class="nota">${nota}</span></label>
      <div class="ajuste__control"><button type="button" class="ajuste__paso" aria-label="Bajar" ${al("click", "moverAjuste", k, -1)}>−</button>
      <span class="ajuste__valor"><input id="ajuste-${k}" type="text" inputmode="numeric" maxlength="3" autocomplete="off" value="${Math.round(a[k] * 100)}">%</span>
      <button type="button" class="ajuste__paso" aria-label="Subir" ${al("click", "moverAjuste", k, 1)}>+</button></div></div>`).join("")}
    <p class="ajustes__pie" id="ajustes-pie">Aplica a los casos nuevos.</p>
    <div class="aviso-modal__botones"><button class="boton boton--secundario" ${al("click", "cerrarModal")}>Cancelar</button>
    <button class="boton boton--primario" ${al("click", "guardarAjustes")}>Guardar</button></div></div>`;
  modal.hidden = false;
  modal.onclick = e => { if (e.target === modal) cerrarModal(); };
}
function moverAjuste(k, paso) {
  const campo = document.getElementById(`ajuste-${k}`);
  campo.value = Math.max(50, Math.min(100, (parseInt(campo.value, 10) || 90) + paso));
}
async function guardarAjustes() {
  const valores = Object.keys(AJUSTES).map(k => [k, document.getElementById(`ajuste-${k}`).value.trim()]);
  const pie = document.getElementById("ajustes-pie");
  const error = texto => { pie.textContent = texto; pie.classList.add("ajustes__pie--error"); };
  if (valores.some(([, v]) => !/^\d{2,3}$/.test(v) || +v < 50 || +v > 100)) return error("Use un número entre 50 y 100.");
  try {
    estado.general.ajustes = await api(`/api/ajustes?${valores.map(([k, v]) => `${k}=${v}`).join("&")}`, { method: "POST" });
    cerrarModal();
    refrescarBandeja();
  } catch (e) { error("No se pudo guardar. Intente de nuevo."); }
}
function avisar(titulo, texto) { preguntar(titulo, texto); }
function preguntar(titulo, texto, si = "", hacer = null, otra = null) {
  const modal = document.getElementById("modal");
  modal.innerHTML = `<div class="aviso-modal__caja" role="dialog" aria-modal="true" aria-label="${esc(titulo)}"><h2>${esc(titulo)}</h2><p>${esc(texto)}</p>
    <div class="aviso-modal__botones"><button class="boton boton--secundario" ${al("click", "cerrarModal")}>${hacer ? "Cancelar" : "Cerrar"}</button>
    ${otra ? `<button class="boton boton--secundario" id="modal-otra">${esc(otra[0])}</button>` : ""}
    ${hacer ? `<button class="boton boton--primario" id="modal-si">${esc(si)}</button>` : ""}</div></div>`;
  modal.hidden = false;
  modal.onclick = e => { if (e.target === modal) cerrarModal(); };
  const boton = document.getElementById("modal-si") || modal.querySelector("button");
  boton.focus();
  if (hacer) boton.onclick = () => { cerrarModal(); hacer(); };
  if (otra) document.getElementById("modal-otra").onclick = () => { cerrarModal(); otra[1](); };
}

const buzon = { cantidad: 50, buscar: "", guardados: false, espera: 0 };
function rutaEstado() { return `/api/estado?cantidad=${buzon.cantidad}&buscar=${encodeURIComponent(buzon.buscar)}${buzon.guardados ? "&guardados=si" : ""}`; }
async function accionBuzon(accion, boton, id = "") {
  if (boton) boton.disabled = true;
  try {
    estado.general.buzon = await api(`/api/buzon/${accion}?id=${encodeURIComponent(id)}`, { method: "POST" });
    if (["ver", "desconectar", "quitar", "carpeta"].includes(accion)) Object.assign(buzon, { cantidad: 50, buscar: "" });
    if (document.activeElement) document.activeElement.blur();
    vistaBandeja();
    refrescarBandeja(true);
    refrescarLlaves();
  } catch (e) { if (boton) boton.disabled = false; avisar("No se pudo completar", e.message); }
}
function buscarBuzon(texto) {
  buzon.buscar = texto;
  buzon.cantidad = 50;
  clearTimeout(buzon.espera);
  buzon.espera = setTimeout(() => refrescarBandeja(true), 250);
}
function quitarBuzon(id) {
  preguntar("Quitar el buzón", "Se borra su permiso de este equipo. Los correos ya procesados se conservan.", "Quitar", () => accionBuzon("quitar", null, id));
}
function alternarGuardados() { buzon.guardados = !buzon.guardados; vistaBandeja(); refrescarBandeja(true); }
function reintentarLista() { refrescarBandeja(true); vistaBandeja(); }
function masBuzon(boton) { boton.disabled = true; buzon.cantidad += 50; refrescarBandeja(true); }
function panelBuzones(b) {
  const a = b.activo;
  const fila = x => `<li class="buzones__uno ${a && x.id === a.id ? "buzones__uno--activo" : ""}">
      <button class="buzones__ver" ${al("click", "accionBuzon", "ver", ESTE, x.id)} ${a && x.id === a.id ? 'aria-current="true"' : ""}>${icono("correo")}<span class="buzones__cuenta">${esc(x.cuenta)}</span>
        <span class="etiqueta etiqueta--${x.error ? "falta" : x.conectado ? "ok" : "neutra"}">${x.error ? "Con problemas" : x.conectado ? "Conectado" : "Desconectado"}</span></button>
      <span class="buzones__acciones">${x.conectado ? `<button class="enlace-btn" ${al("click", "accionBuzon", "desconectar", ESTE, x.id)}>Desconectar</button>` : ""}
        ${!x.con_clave || !x.conectado ? `<button class="enlace-btn" ${al("click", "accionBuzon", "reconectar", ESTE, x.id)}>${x.conectado ? "Renovar permiso" : "Conectar"}</button>` : ""}
        ${x.con_clave ? "" : `<button class="enlace-btn" ${al("click", "quitarBuzon", x.id)}>Quitar</button>`}</span></li>`;
  const linea = b.lista.length === 1 && b.lista[0].conectado && !b.lista[0].error && !b.ingreso && !b.error;
  return `<section class="tarjeta buzones ${linea ? "buzones--linea" : ""}"><div class="tarjeta__cabeza"><h2>${icono("bandeja")}Buzones</h2>
      ${b.formas && !b.ingreso ? `<button class="boton boton--secundario boton--chico" ${al("click", "accionBuzon", "agregar", ESTE)}>Agregar buzón</button>` : ""}</div>
    ${b.lista.length ? `<ul class="buzones__lista">${b.lista.map(fila).join("")}</ul>` : `<p>Agregue un buzón para ver los correos que llegan.</p>`}
    ${panelIngreso(b)}
    <div class="buzones__pie">${b.destinos.length ? `<div class="buzon__campo buzones__destino"><span>Al radicar, mover el correo a</span>${elegir({ clave: "buzon:destino", valor: b.destino ? b.destino.id : "", mostrar: b.destino ? b.destino.nombre : "", vacio: "Elija una carpeta", opciones: b.destinos.map(c => [c.id, c.nombre]), alElegir: v => accionBuzon("destino", null, v) })}</div>` : ""}<button class="enlace-btn" ${al("click", "alternarGuardados")}>${buzon.guardados ? "Volver al buzón" : "Ver los casos guardados"}</button></div></section>`;
}
function panelIngreso(b) {
  const i = b.ingreso;
  if (!i && !b.error) return "";
  return `<div class="ingreso">
    ${i ? `<ol class="ingreso__pasos"><li>Abra <a href="${esc(/^https:\/\//.test(i.direccion) ? i.direccion : "#")}" target="_blank" rel="noopener noreferrer">${esc(i.direccion.replace("https://", ""))}</a></li>
        <li>Escriba este código:<div class="ingreso__codigo"><b>${esc(i.codigo)}</b><button class="boton boton--secundario boton--chico" ${al("click", "copiar", i.codigo, ESTE)}>Copiar</button></div></li>
        <li>Entre con la cuenta del buzón y acepte el permiso de lectura.</li></ol>
      <p class="nota ingreso__espera"><span class="cargando">Esperando el ingreso…</span><span>El código sirve hasta las ${new Date(i.vence_en * 1000).toLocaleTimeString("es-CO", { hour: "numeric", minute: "2-digit" })}</span></p>` : ""}
    ${b.error ? `<div class="aviso aviso--alerta">${icono("alerta")}${esc(b.error)}</div>` : ""}
    <div class="ingreso__botones">${b.formas > 1 ? `<button class="boton boton--secundario boton--chico" ${al("click", "accionBuzon", "otra", ESTE)}>Probar otra forma de ingreso</button>` : ""}
      <button class="enlace-btn" ${al("click", "accionBuzon", "cancelar", ESTE)}>Cancelar</button></div></div>`;
}
function barraBuzon(g) {
  const b = g.buzon.activo;
  return `${b.error ? `<div class="aviso aviso--alerta">${icono("alerta")}${esc(b.error)}</div>` : ""}
    <div class="buzon"><div class="buzon__campo"><span>Carpeta</span>${elegir({ clave: "buzon:carpeta", valor: b.carpeta || "", mostrar: (b.carpetas.find(c => c.id === b.carpeta) || {}).nombre || "", vacio: "Elija una carpeta", opciones: b.carpetas.map(c => [c.id, `${c.nombre} (${c.total})`]), alElegir: v => accionBuzon("carpeta", null, v) })}</div>
      <label class="buzon__campo buzon__campo--ancho">Buscar<input id="buzon-buscar" type="search" value="${esc(buzon.buscar)}" placeholder="Remitente, asunto o texto" ${al("input", "buscarBuzon", VALOR)}></label>
      <span class="nota buzon__estado">${b.completa ? "Al día con el buzón" : `<span class="cargando">Trayendo correos…</span>`}</span></div>`;
}

function avisoAutomatico(a) {
  if (!a || !a.activo) return "";
  const partes = [`${a.hechos} ${a.hechos === 1 ? "listo" : "listos"}`, a.en_proceso ? `${a.en_proceso} en proceso` : "", a.en_espera ? `${a.en_espera} en espera` : "",
    a.sin_terminar ? `<button type="button" class="enlace-btn" ${al("click", "irSinTerminar")}>${a.sin_terminar} sin terminar</button>` : ""];
  return `<div class="aviso aviso--${a.error ? "alerta" : "info"}" role="status">${icono(a.error ? "alerta" : "chispa")}<span><b>Automático:</b> ${a.error ? esc(a.error) : partes.filter(Boolean).join(" · ")}</span></div>`;
}
function irSinTerminar() {
  const fila = [...document.querySelectorAll(".correo-item")].find(x => x.querySelector(".etiqueta--falta"));
  if (fila) fila.scrollIntoView({ block: "center" });
}

const refresco = { enCurso: false, otra: false };
async function refrescarBandeja(siempre = false) {
  const g = estado.general;
  if (!g || !siempre && location.hash.replace(/^#\/?/, "") !== "") return;
  // Una sola consulta a la vez: si el servidor tarda, los tics no se apilan ni se pisan.
  if (refresco.enCurso) { refresco.otra = refresco.otra || siempre; return; }
  refresco.enCurso = true;
  try {
    const ruta = rutaEstado(), nuevo = await api(ruta);
    if (ruta !== rutaEstado()) return;
    const firma = x => JSON.stringify([x.buzon, x.automatico, x.coinciden, x.resumen, x.bandeja.map(m => [m.id, !!m.escaneados, m.radicado, m.cerrado, m.adjuntos.length, m.en_curso, m.en_turno, m.vista]), x.grupos,
      x.reclasificaciones && [x.reclasificaciones.cargando, x.reclasificaciones.al_dia, x.reclasificaciones.error, x.reclasificaciones.lista.map(m => [m.id, m.en_curso, m.vista, m.corrida])],
      x.formulario_web && [x.formulario_web.cargando, x.formulario_web.al_dia, x.formulario_web.error, x.formulario_web.lista.map(m => [m.numero, cuantos(m.correos)])]]);
    const cambio = firma(nuevo) !== firma(estado.general);
    estado.general = nuevo;
    if (cambio && !elegirAbierto && location.hash.replace(/^#\/?/, "") === "") vistaBandeja();
  } catch (e) { /* se reintenta en el siguiente ciclo */ }
  finally {
    refresco.enCurso = false;
    if (refresco.otra) { refresco.otra = false; refrescarBandeja(true); }
  }
}

function pintar() {
  const partes = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  if (partes[0] === "caso" && /^[a-z0-9-]{1,80}$/.test(partes[1] || "") || partes[0] === "caso" && window.operacion && /^[a-z0-9_]{1,80}$/.test(partes[1] || "")) {
    const vista = partes[2] || "recepcion";
    cargarCorrida(partes[1]);
    pintarPasos(partes[1], vista);
    const c = estado.corridas[partes[1]];
    if (!c) { app.innerHTML = `<div class="tarjeta"><span class="cargando">Cargando el caso…</span></div>`; return; }
    window.scrollTo(0, 0);
    if (c.estado === "en_curso" || vivo.id === c.id && vista === "recepcion") { vistaEnVivo(c); return; }
    cerrarVivo();
    if (vista !== "recepcion" && c.estado === "error") app.innerHTML = `<div class="aviso aviso--alerta">${icono("alerta")}No se pudo terminar. Use Reprocesar.</div>`;
    else ({ recepcion: vistaRecepcion, analisis: vistaAnalisis, decision: vistaDecision, despues: vistaDespues }[vista] || vistaRecepcion)(c);
    return;
  }
  cerrarVivo();
  navPasos.hidden = true;
  vistaBandeja();
  window.scrollTo(0, 0);
}

const PASOS = [["recepcion", "Lectura y análisis"], ["analisis", "Datos"], ["decision", "Radicar"], ["despues", "Comparación"]];
const PASOS_PQRD = [["recepcion", "Lectura y análisis"], ["analisis", "Datos"], ["decision", "Propuesta"]];
function sinComparar(c) { return !!(c && c.mensaje && ["buzon", "reclasificacion"].includes(c.mensaje.origen)); }
function esReclasificacion(c) { return !!(c && c.mensaje && c.mensaje.origen === "reclasificacion"); }
function pintarPasos(id, vista) {
  const c = estado.corridas[id];
  const pasos = esReclasificacion(c) ? PASOS_PQRD : sinComparar(c) ? PASOS.slice(0, 3) : PASOS;
  const listo = c && c.estado === "terminada";
  const actual = Math.max(0, pasos.findIndex(([clave]) => clave === vista));
  const r = c && c.resultado;
  const m = c && mensajeBandeja(c.caso);
  const titulo = r ? (r.presentacion && r.presentacion.asunto) || (r.correo && r.correo.de && r.correo.de.nombre) || "" : (m && m.asunto) || "";
  navPasos.hidden = false;
  navPasos.innerHTML = `<button class="volver" ${al("click", "ir", "#/")}>${icono("izquierda")}Bandeja de entrada</button>
    ${titulo && vista !== "analisis" ? `<span class="caso-titulo" title="${esc(titulo)}">${esc(titulo)}</span>` : ""}
    <div class="pasos__lista">` + pasos.map(([clave, nombre], i) => `${i ? '<span class="paso-sep" aria-hidden="true"></span>' : ""}
      <button class="paso ${i === actual ? "paso--activo" : ""} ${i < actual && listo ? "paso--hecho" : ""}" ${i > 0 && !listo ? "disabled" : ""}
        ${i === actual ? 'aria-current="step"' : ""} ${al("click", "ir", `#/caso/${id}/${clave}`)}><b>${i < actual && listo ? icono("check") : i + 1}</b>${nombre}</button>`).join("") + `</div>
    ${listo && r && permite("casos.procesar") ? `<button class="boton boton--secundario boton--chico pasos__reprocesar" ${al("click", "procesar", c.caso, ESTE, c.id)} title="${esc(cuandoProceso(c))}. Vuelve a leer y analizar el correo">${icono("reloj")}Reprocesar</button>
    <button class="boton boton--secundario boton--chico pasos__docs" ${al("click", "abrirVisor", id)}>${icono("clip")}Documentos (${documentosDe(c).length})</button>` : ""}`;
}

function cuandoProceso(x) {
  const d = new Date(x.procesado_en || "");
  const dia = isNaN(d) ? "" : d.toLocaleDateString("es-CO", { day: "numeric", month: "short" }) + ", " + d.toLocaleTimeString("es-CO", { hour: "numeric", minute: "2-digit" });
  return dia ? `Procesado ${dia}` : "Procesado";
}

function limpio(t) {
  let s = String(t ?? "").trim();
  if (/^[a-z0-9]+(_[a-z0-9]+)+(:[\w ]+)*$/.test(s)) { s = s.split(":")[0].replace(/_/g, " "); s = s[0].toUpperCase() + s.slice(1); }
  s = s.replace(/(^|[\s'"«(])'?([a-z]+(?:_[a-z]+)+)'?(?=[\s'"»),.;:]|$)/g, (m, antes, codigo) => antes + codigo.replace(/_/g, " "));
  return s.replace(/\bIa\b/g, "IA");
}

function horaCorreo(texto) {
  const d = new Date(texto);
  if (isNaN(d)) return esc(texto || "");
  return `<span class="correo-fecha__dia">${d.toLocaleDateString("es-CO", { day: "2-digit", month: "short", year: "numeric" })}</span>
    <span class="correo-fecha__hora">${d.toLocaleTimeString("es-CO", { hour: "2-digit", minute: "2-digit" })}</span>`;
}
function vistaBandeja() {
  const g = estado.general, b = g.buzon, real = !!(b && b.conectado && !buzon.guardados), guardados = !b || buzon.guardados;
  const enPqrd = !!g.reclasificaciones && buzon.vista === "pqrd";
  const enWeb = !!g.formulario_web && buzon.vista === "web";
  const foco = document.activeElement && document.activeElement.id === "buzon-buscar" ? document.activeElement.selectionStart : null;
  const enPestana = !!(document.activeElement && document.activeElement.closest && document.activeElement.closest(".vista-bandeja"));
  let lista;
  try { lista = enWeb ? listaWeb(g.formulario_web) : enPqrd ? listaPqrd(g.reclasificaciones) : listaCorreos(g, real, guardados); }
  catch (e) { console.error(e); lista = listaFallida(); }
  const reales = g.origen === "externo";
  app.innerHTML = `<div class="bandeja">
    ${g.aviso ? `<div class="aviso aviso--aviso aviso--grande">${esc(g.aviso)}</div>` : ""}
    <div class="encabezado"><div><h1>Bandeja de entrada</h1>
      ${!real && !guardados ? "<p>Conecte un buzón para ver los correos que llegan.</p>" : b && guardados ? "<p>Casos guardados, ya radicados.</p>" : reales ? "" : "<p>Correos de ejemplo, con datos ficticios.</p>"}</div>${selectorBandeja(g)}</div>
    ${avisoAutomatico(g.automatico)}${b ? panelBuzones(b) : ""}
    ${lista}</div>`;
  const campo = foco == null ? null : document.getElementById("buzon-buscar");
  if (campo) { campo.focus(); campo.setSelectionRange(foco, foco); }
  else if (enPestana) { const activa = document.querySelector(".vista-bandeja__op--activa"); if (activa) activa.focus(); }
}
function listaCorreos(g, real, guardados) {
  const b = g.buzon;
  const fila = m => {
    const de = m.de || {};
    const tipos = [...new Set(m.adjuntos.map(a => (a.tipo || "").includes("pdf") ? "PDF" : (a.tipo || "").startsWith("image/") ? "imagen" : "documento"))];
    const r = m.resultado, visto = !!r;
    return `<li class="correo-item ${visto ? "correo-item--visto" : ""}">
      <span class="avatar" aria-hidden="true">${iniciales(de.nombre || de.correo)}</span>
      <div class="correo-item__cuerpo">
        <div class="correo-item__linea"><span class="correo-item__de">${esc(de.nombre || de.correo || "Remitente desconocido")}</span>
          ${de.correo && de.correo !== de.nombre ? `<span class="correo-item__direccion">${esc(de.correo)}</span>` : ""}</div>
        <div class="correo-item__asunto correo-item__asunto--linea" title="${esc(m.asunto || "")}">${m.asunto ? esc(m.asunto) : '<span class="vacio">Sin asunto</span>'}${m.extracto ? `<span class="correo-item__extracto"> · ${esc(m.extracto)}</span>` : ""}</div>
        ${m.origen === "ficticio" && m.que_muestra ? `<div class="correo-item__nota">${esc(m.que_muestra)}</div>` : ""}
        <div class="correo-item__marcas">
          ${m.canal_codigo !== "correo" ? `<span class="etiqueta etiqueta--neutra">${esc(m.canal)}</span>` : ""}
          ${!m.adjuntos.length && m.con_adjuntos ? `<span class="etiqueta etiqueta--neutra">${icono("clip")}Con adjuntos</span>` : ""}
          ${m.adjuntos.length ? `<span class="etiqueta etiqueta--neutra" title="${esc(m.adjuntos.map(a => a.nombre).join(", "))}">${icono("clip")}${plural(m.adjuntos.length, "adjunto")} · ${tipos.join(", ")}</span>` : ""}
          ${m.en_curso ? `<span class="etiqueta etiqueta--info">${m.grupo === "reprocesando" ? "Reprocesando…" : "Procesando…"}</span>` : visto ? `${m.cerrado ? etiquetaCierre(m.cerrado) : r.no_corresponde ? etiquetaArea(r.no_corresponde) : `<span class="etiqueta etiqueta--${r.faltan || r.revisar ? "aviso" : "ok"}">${icono(r.faltan || r.revisar ? "alerta" : "check")}${r.ruta === "automatica" ? "Lista para radicar" : r.faltan || r.revisar ? [r.faltan ? `Falta${r.faltan > 1 ? "n" : ""} ${r.faltan}` : "", r.revisar ? `${r.revisar} por confirmar` : ""].filter(Boolean).join(" · ") : "Confirme y radique"}</span>`}
            ${r.tipo_solicitud ? `<span class="correo-item__tipo">${esc(r.tipo_solicitud)}</span>` : ""}<span class="nota">${esc(cuandoProceso(m))}</span>` : m.fallo ? "" : `<span class="etiqueta etiqueta--neutra">${m.en_turno ? "En turno" : "Sin procesar"}</span>`}
          ${m.radicado ? `<span class="etiqueta etiqueta--ok">${icono("check")}Radicado ${esc(m.radicado)}</span>` : ""}
          ${m.asociado_a ? `<span class="etiqueta etiqueta--info" title="${esc(m.asociado_a.asunto || "")}">Mismo correo que el de ${esc(quien(m.asociado_a))}: se trabaja allí</span>` : ""}
          ${(m.asociados || []).length ? `<span class="etiqueta etiqueta--info">También llegó por otra vía (${m.asociados.length})</span>` : ""}
          ${m.fallo && !m.en_curso ? `<span class="etiqueta etiqueta--falta">El último intento no terminó</span>` : ""}
        </div>
      </div>
      <div class="correo-item__lado"><div class="correo-fecha">${horaCorreo(m.recibido)}</div>
        <div class="correo-item__botones">${visto && !m.en_curso && r.listos != null ? `<span class="correo-item__listos" title="Datos listos">${anillo(r.listos, "Datos listos", "anillo--chico")}</span>` : ""}${m.sin_avance ? "" : m.en_curso ? `<button class="boton boton--secundario boton--chico" ${al("click", "procesar", m.id, ESTE)}>Ver avance</button>`
          : visto ? `${permite("casos.procesar") ? `<button class="boton boton--secundario boton--chico" ${al("click", "procesar", m.id, ESTE, m.vista || "")} title="Vuelve a leer y analizar el correo">${icono("reloj")}Reprocesar</button>` : ""}<button class="boton boton--primario boton--chico" ${al("click", "ir", `#/caso/${m.corrida}/analisis`)}>Abrir</button>`
          : !m.en_turno && permite("casos.procesar") ? `<button class="boton boton--primario boton--chico" ${al("click", "procesar", m.id, ESTE, m.vista || "")}>${icono("chispa")}Procesar</button>` : ""}</div></div>
    </li>`;
  };
  const items = g.bandeja.length ? gruposBandeja(g, fila) : "";
  const { total, con_anexos: conAnexos, escaneados, procesados: hechos } = g.resumen;
  return `${real ? barraBuzon(g) : ""}
    ${!real && !guardados ? "" : `<div class="cifras">
      ${cifra("bandeja", real ? "Correos en la carpeta" : "Correos recibidos", total)}
      ${cifra("clip", "Con anexos", conAnexos, total ? `${Math.round(100 * conAnexos / total)} % de los correos` : "")}
      ${hechos ? cifra("documento", "Escaneados", escaneados) : ""}
      ${cifra("check", "Procesados", `${hechos} de ${total}`)}
    </div>
    ${items || `<div class="tarjeta tarjeta--lista"><p class="vacio" style="padding:1.25rem">${real && !b.activo.completa ? "Trayendo los correos del buzón…" : buzon.buscar ? "Ningún correo coincide con la búsqueda." : "No hay mensajes."}</p></div>`}
    ${g.coinciden > g.bandeja.length ? `<div class="buzon__mas"><button class="boton boton--secundario" ${al("click", "masBuzon", ESTE)}>Ver más (${g.bandeja.length} de ${g.coinciden})</button></div>` : ""}`}`;
}
const RECIENTES = 10;
function grupoDe(m) { return m.grupo === "reprocesando" ? m.grupo : m.en_curso ? "en_curso" : m.resultado ? "procesados" : "pendientes"; }
function gruposBandeja(g, fila) {
  const cuantas = g.grupos || {}, partes = { en_curso: [], reprocesando: [], procesados: [], pendientes: [] };
  g.bandeja.forEach(m => partes[grupoDe(m)].push(m));
  const titulos = { en_curso: "Procesando ahora", reprocesando: "Reprocesando", procesados: "Procesados", pendientes: "Por procesar" };
  const varios = Object.values(partes).filter(p => p.length).length > 1;
  return Object.entries(partes).filter(([, lista]) => lista.length).map(([grupo, lista]) => {
    const plegado = varios && grupo === "procesados" && !buzon.todos && !buzon.buscar && lista.length > RECIENTES;
    const total = Math.max(cuantas[grupo] || 0, lista.length);
    return `<div class="tarjeta tarjeta--lista"><ul class="correos">${varios || grupo === "en_curso" ? `<li class="correos__grupo">${titulos[grupo]} <span>${total}</span></li>` : ""}${(plegado ? lista.slice(0, RECIENTES) : lista).map(fila).join("")}${
      plegado ? `<li class="correos__mas"><button type="button" class="enlace-btn" ${al("click", "verProcesados")}>Ver los demás procesados (${total - RECIENTES})</button></li>` : ""}</ul></div>`;
  }).join("");
}
function verProcesados() { buzon.todos = true; vistaBandeja(); }
function listaFallida() {
  return `<div class="tarjeta tarjeta--lista"><div class="estado-lista"><span>No se pudo mostrar esta lista.</span>
    <button type="button" class="boton boton--secundario boton--chico" ${al("click", "reintentarLista")}>Reintentar</button></div></div>`;
}

function selectorBandeja(g) {
  const r = g.reclasificaciones, w = g.formulario_web;
  if (!r && !w) return "";
  const pqrd = !!r && buzon.vista === "pqrd", web = !!w && buzon.vista === "web", n = r ? cuantos(r.lista) : 0;
  return `<div class="vista-bandeja" role="tablist" aria-label="Qué ver en la bandeja">
    <button type="button" role="tab" class="vista-bandeja__op ${pqrd || web ? "" : "vista-bandeja__op--activa"}" aria-selected="${!pqrd && !web}" ${al("click", "verBandeja", "")}>${icono("correo")}Correos</button>
    ${r ? `<button type="button" role="tab" class="vista-bandeja__op ${pqrd ? "vista-bandeja__op--activa" : ""}" aria-selected="${pqrd}" ${al("click", "verBandeja", "pqrd")}>${icono("formulario")}Reclasificaciones de PQRD pendientes${n ? `<span class="vista-bandeja__cuenta">${n}</span>` : ""}</button>` : ""}
    ${pestanaWeb(w, web)}</div>`;
}
function verBandeja(vista) { buzon.vista = vista; vistaBandeja(); }
const cuantos = x => Array.isArray(x) ? x.length : 0;
const varios = x => Array.isArray(x) ? x : [];
function sinLista(x, cual, vacio) {
  if (x.error) return `<div class="estado-lista"><span>${esc(x.error)}</span>${botonReintentar(cual)}</div>`;
  if (x.cargando || !x.al_dia) return `<div class="estado-lista"><span class="cargando">Consultando el gestor documental…</span></div>`;
  return `<p class="vacio" style="padding:1.25rem">${vacio}</p>`;
}
function avisoConsulta(x, cual) {
  return x.error ? `<div class="aviso aviso--alerta">${icono("alerta")}<span>${esc(x.error)}</span>${botonReintentar(cual)}</div>` : "";
}
function botonReintentar(cual) {
  if (!permite("casos.procesar")) return "";
  return `<button type="button" class="boton boton--secundario boton--chico" ${al("click", "reintentarConsulta", cual, ESTE)}>Reintentar</button>`;
}
async function reintentarConsulta(cual, boton) {
  if (boton) boton.disabled = true;
  try { estado.general[cual] = await api(`/api/reintentar/${cual}`, { method: "POST" }); }
  catch (e) { /* el siguiente refresco muestra cómo quedó */ }
  if (location.hash.replace(/^#\/?/, "") === "") vistaBandeja();
}
function pestanaWeb(w, activa) {
  if (!w) return "";
  const n = varios(w.lista).filter(m => cuantos(m.faltantes) + cuantos(m.incoherencias) + cuantos(m.duplicados) + cuantos(m.correos)).length;
  return `<button type="button" role="tab" class="vista-bandeja__op ${activa ? "vista-bandeja__op--activa" : ""}" aria-selected="${activa}" ${al("click", "verBandeja", "web")}>${icono("formulario")}Formulario web${n ? `<span class="vista-bandeja__cuenta">${n}</span>` : ""}</button>`;
}
function listaWeb(w) {
  const lista = varios(w.lista), items = lista.map(itemWeb).join("");
  const cuenta = f => lista.filter(f).length, faltan = cuenta(m => cuantos(m.faltantes)), dudas = cuenta(m => cuantos(m.incoherencias));
  const repetidos = cuenta(m => cuantos(m.duplicados) + cuantos(m.correos));
  return `${items ? avisoConsulta(w, "formulario_web") : ""}
    <div class="aviso aviso--info">${icono("info")}<span>Estas solicitudes ya quedaron radicadas en el gestor documental cuando la persona envió el formulario web. Aquí solo se revisan: no se radica ni se cambia nada.</span></div>
    <div class="cifras">${cifra("formulario", `Radicados en los últimos ${plural(w.dias, "día")}`, lista.length)}
      ${cifra("alerta", "Les falta un dato obligatorio", faltan, "", faltan ? "falta" : "")}
      ${cifra("info", "Con un dato que no cuadra", dudas, "", dudas ? "aviso" : "")}
      ${cifra("correo", "Posible solicitud repetida", repetidos, "", repetidos ? "aviso" : "")}</div>
    <div class="tarjeta tarjeta--lista">${items ? `<ul class="correos">${items}</ul>` : sinLista(w, "formulario_web", `No hay radicados del formulario web en los últimos ${plural(w.dias, "día")}.`)}</div>`;
}
function itemWeb(m) {
  const dato = (nombre, valor) => valor ? `<span class="etiqueta etiqueta--neutra">${esc(nombre)}: ${esc(valor)}</span>` : "";
  const avisos = [...varios(m.faltantes).map(f => `<span class="etiqueta etiqueta--falta">${icono("alerta")}Falta: ${esc(f)}</span>`),
    ...varios(m.incoherencias).map(i => `<span class="etiqueta etiqueta--aviso">${icono("info")}${esc(i)}</span>`),
    ...varios(m.duplicados).map(d => `<span class="etiqueta etiqueta--aviso" title="Mismo afectado, ${esc(String(d.horas))} horas de diferencia">${icono("correo")}Mismo afectado en el radicado ${esc(d.numero)} (${esc(d.canal)})</span>`),
    ...varios(m.correos).map(c => `<span class="etiqueta etiqueta--aviso" title="${esc(c.asunto || "")}">${icono("correo")}También escribió al buzón: «${esc(c.asunto || "Sin asunto")}»</span>`)];
  const limpio = !avisos.length;
  return `<li class="correo-item correo-item--visto">
    <span class="avatar avatar--pqrd" aria-hidden="true">${icono("formulario")}</span>
    <div class="correo-item__cuerpo">
      <div class="correo-item__linea"><span class="correo-item__de">Radicado ${esc(m.numero)}</span>
        <span class="correo-item__tipo">${m.tipo_solicitud ? esc(m.tipo_solicitud) : '<span class="vacio">Sin tipo de solicitud</span>'}</span></div>
      <div class="correo-item__asunto">${esc(m.nombre_afectado || "Afectado sin nombre")}${m.documento_afectado ? ` · documento ${esc(m.documento_afectado)}` : ""}</div>
      ${m.descripcion ? `<div class="correo-item__extracto">${esc(m.descripcion)}</div>` : ""}
      <div class="correo-item__marcas">
        ${dato("Radica", m.nombre_remitente)}${dato("Correo", m.correo_remitente || m.correo_afectado)}${dato("Teléfono", m.telefono_remitente || m.telefono_afectado)}${dato("Siniestro", m.siniestro)}
        ${m.del_formulario ? "" : `<span class="etiqueta etiqueta--neutra">Cargado por una persona en el canal web</span>`}
      </div>
      <div class="correo-item__marcas">${limpio ? `<span class="etiqueta etiqueta--ok">${icono("check")}Datos completos y sin repetidos</span>` : avisos.join("")}</div>
    </div>
    <div class="correo-item__lado"><div class="correo-fecha">${horaCorreo(m.fecha)}</div></div>
  </li>`;
}
const PROPUESTA = { aprobar: ["ok", "check"], rechazar_no_ml: ["falta", "cruz"] };
const yaRecibida = p => !!p && !!(p.ya_recibida || cuantos(p.duplicados) + cuantos(p.correos));
function listaPqrd(r) {
  const lista = varios(r.lista), items = lista.map(itemPqrd).join("");
  const hechas = lista.filter(m => m.resultado && m.resultado.propuesta), cuenta = d => hechas.filter(m => m.resultado.propuesta.decision === d).length;
  return `${items ? avisoConsulta(r, "reclasificaciones") : ""}
    <p class="nota">PQRD pidió pasar estos radicados a Medicina Laboral. Se analizan como cualquier solicitud y se propone aprobar o rechazar; la decisión se toma en el gestor documental.</p>
    <div class="cifras">${cifra("formulario", "Pendientes en el gestor documental", lista.length)}
      ${cifra("check", "Proponer aprobar", cuenta("aprobar"), hechas.length ? `de ${hechas.length} analizadas` : "")}
      ${cifra("alerta", "Con una solicitud ya recibida", hechas.filter(m => yaRecibida(m.resultado.propuesta)).length, "", hechas.some(m => yaRecibida(m.resultado.propuesta)) ? "aviso" : "")}
      ${cifra("cruz", "No son de Medicina Laboral", cuenta("rechazar_no_ml"), "", cuenta("rechazar_no_ml") ? "falta" : "")}</div>
    <div class="tarjeta tarjeta--lista">${items ? `<ul class="correos">${items}</ul>` : sinLista(r, "reclasificaciones", "No hay reclasificaciones pendientes.")}</div>`;
}
function itemPqrd(m) {
  const p = m.pqrd || {}, r = m.resultado, de = m.de || {}, pr = r && r.propuesta;
  const [nivel, ic] = pr ? PROPUESTA[pr.decision] || ["neutra", "info"] : [];
  return `<li class="correo-item ${r ? "correo-item--visto" : ""}">
    <span class="avatar avatar--pqrd" aria-hidden="true">${icono("formulario")}</span>
    <div class="correo-item__cuerpo">
      <div class="correo-item__linea"><span class="correo-item__de">${esc(de.nombre || de.correo || "Remitente sin dato")}</span>
        ${de.correo && de.correo !== de.nombre ? `<span class="correo-item__direccion">${esc(de.correo)}</span>` : ""}</div>
      <div class="correo-item__asunto">${m.asunto ? esc(m.asunto) : '<span class="vacio">Sin asunto</span>'}</div>
      ${m.extracto ? `<div class="correo-item__extracto">${esc(m.extracto)}</div>` : ""}
      <div class="correo-item__marcas"><span class="etiqueta etiqueta--naranja">PQRD ${esc(p.numero_pqrd || "")}</span>
        <span class="etiqueta etiqueta--neutra">${p.estado === "PENDIENTE" ? "Por aprobar en PQRD" : "Por decidir en Medicina Laboral"}</span>
        ${p.documentos ? `<span class="etiqueta etiqueta--neutra">${icono("clip")}${plural(p.documentos, "documento")} en el gestor documental</span>` : ""}
        ${p.correos ? `<span class="etiqueta etiqueta--info">${icono("correo")}También llegó por correo</span>` : ""}
        ${m.en_curso ? `<span class="etiqueta etiqueta--info">Procesando…</span>` : pr ? `<span class="etiqueta etiqueta--${nivel}">${icono(ic)}${esc(pr.texto)}</span>
          ${yaRecibida(pr) ? `<span class="etiqueta etiqueta--aviso">${icono("alerta")}Ya recibida</span>` : ""}
          ${r.tipo_solicitud ? `<span class="correo-item__tipo">${esc(r.tipo_solicitud)}</span>` : ""}<span class="nota">${esc(cuandoProceso(m))}</span>` : m.fallo ? `<span class="etiqueta etiqueta--falta">El último intento no terminó</span>` : `<span class="etiqueta etiqueta--neutra">Sin procesar</span>`}
      </div></div>
    <div class="correo-item__lado"><div class="correo-fecha">${horaCorreo(p.fecha_pqrd || m.recibido)}</div>
      <div class="correo-item__botones">${r && !m.en_curso && r.listos != null ? `<span class="correo-item__listos" title="Datos listos">${anillo(r.listos, "Datos listos", "anillo--chico")}</span>` : ""}${m.en_curso ? `<button class="boton boton--secundario boton--chico" ${al("click", "procesar", m.id, ESTE)}>Ver avance</button>`
        : r ? `${permite("casos.procesar") ? `<button class="boton boton--secundario boton--chico" ${al("click", "procesar", m.id, ESTE, m.vista || "")} title="Vuelve a leer y analizar la solicitud">${icono("reloj")}Reprocesar</button>` : ""}<button class="boton boton--primario boton--chico" ${al("click", "ir", `#/caso/${m.corrida}/decision`)}>Abrir</button>`
        : permite("casos.procesar") ? `<button class="boton boton--primario boton--chico" ${al("click", "procesar", m.id, ESTE, m.vista || "")}>${icono("chispa")}Procesar</button>` : ""}</div></div>
  </li>`;
}
function radicadoPqrd(x) {
  const cuando = x.horas == null ? "" : x.horas < 1 ? "a la misma hora" : x.horas < 48 ? `a ${plural(x.horas, "hora")}` : `a ${plural(Math.round(x.horas / 24), "día")}`;
  return `<li class="pqrd__radicado"><b>${esc(x.numero)}</b><span>${esc([x.tipo_solicitud, x.fecha ? fecha(x.fecha) : "", cuando ? `${cuando} del PQRD` : ""].filter(Boolean).join(" · "))}</span>
    ${x.mismo_correo ? `<span class="etiqueta etiqueta--aviso">Mismo remitente</span>` : ""}<button type="button" class="enlace-btn" ${al("click", "copiar", x.numero, ESTE)}>Copiar número</button></li>`;
}
function correoPqrd(casoId) {
  const m = ((estado.general || {}).bandeja || []).find(x => x.id === casoId);
  if (!m) return `<li class="pqrd__radicado"><b>Correo ya recibido</b><span>Está en el buzón de Medicina Laboral</span></li>`;
  return `<li class="pqrd__radicado"><b>${esc(quien(m))}</b><span>${esc(m.asunto || "")} · ${fecha(m.recibido)}</span>
    ${m.radicado ? `<span class="etiqueta etiqueta--ok">${icono("check")}Radicado ${esc(m.radicado)}</span>` : ""}
    ${m.corrida ? `<button type="button" class="enlace-btn" ${al("click", "ir", `#/caso/${m.corrida}/recepcion`)}>Abrir el correo</button>` : ""}</li>`;
}
function tarjetaPqrd(o) {
  const docs = o.documentos.length ? `<ul class="pqrd__docs">${o.documentos.map(d => `<li>${tipoAdjunto(d.formato === "PDF" ? "application/pdf" : "")}<span>${esc(d.nombre)}</span><span class="nota">${esc(d.formato)} · ${esc(d.tamano_kb)} KB</span></li>`).join("")}</ul>
      <p class="nota">Estos documentos se abren en el gestor documental, en el radicado ${esc(o.numero_pqrd)}.</p>` : `<p class="vacio">El radicado de PQRD no tiene documentos.</p>`;
  return `<section class="tarjeta pqrd"><div class="tarjeta__cabeza"><h2>${icono("formulario")}Radicado de PQRD ${esc(o.numero_pqrd)}</h2>
      <span class="etiqueta etiqueta--neutra">${o.estado === "PENDIENTE" ? "Por aprobar en PQRD" : "Por decidir en Medicina Laboral"}</span></div>
    <dl class="ficha">${o.fecha_pqrd ? `<dt>Radicado en PQRD</dt><dd>${fecha(o.fecha_pqrd)}</dd>` : ""}
      ${o.motivo ? `<dt>Por qué lo envía PQRD</dt><dd>${esc(o.motivo)}</dd>` : ""}
      ${o.descripcion ? `<dt>Descripción de PQRD</dt><dd>${esc(o.descripcion)}</dd>` : ""}
      ${o.tipo_solicitud_prellenado ? `<dt>Tipo de solicitud que propone PQRD</dt><dd>${esc(o.tipo_solicitud_prellenado)}</dd>` : ""}</dl>
    <h3>Documentos del radicado</h3>${docs}</section>`;
}
function cambioPqrd(x, ic) {
  return `<li class="cambio cambio--difiere"><span class="cambio__nombre">${esc(x.etiqueta)}</span>
    <span class="cambio__valores"><span class="cambio__antes">${esc(x.prellenado)}</span><span class="cambio__flecha">${icono(ic)}</span><span class="cambio__despues">${esc(x.sugerido)}</span></span></li>`;
}
function vistaPropuesta(c) {
  const o = c.resultado.reclasificacion, p = o.propuesta;
  if (!p) { app.innerHTML = `<div class="tarjeta">Sin propuesta.</div>`; return; }
  const [nivel, ic] = PROPUESTA[p.decision];
  const pr = c.resultado.presentacion || {};
  const datos = { ...(pr.datos || { total: 0, atencion: 0, revisar: [], categorias: [] }), faltan: faltantes(c) };
  const pe = p.pertinencia;
  const parecidas = pe && pe.parecidas ? ` De ${pe.parecidas} reclasificaciones parecidas, Medicina Laboral rechazó ${pe.parecidas_rechazadas}.` : "";
  const motivo = pe && pe.motivo ? `${esc(pe.motivo)}${pe.confianza ? ` (${pct(pe.confianza)})` : ""}` : "";
  const porque = p.decision === "rechazar_no_ml" ? `${motivo || "No corresponde a un trámite de Medicina Laboral."}${parecidas}`
    : `Corresponde a Medicina Laboral${p.tipo_solicitud ? `: ${esc(p.tipo_solicitud)}` : ""}${p.confianza_tipo != null ? ` (${pct(p.confianza_tipo)})` : ""}.${motivo ? ` ${motivo}` : ""}${parecidas}`;
  const bandeja = (estado.general || {}).bandeja || [];
  const porCorreo = [...new Set([...(p.radicados_por_correo || []),
    ...p.correos.map(id => (bandeja.find(x => x.id === id) || {}).radicado).filter(Boolean)])];
  const recibida = porCorreo.length ? `<div class="aviso aviso--alerta">${icono("alerta")}<span><b>Ya radicado por correo: ${porCorreo.map(esc).join(", ")}.</b> Revíselo antes de aprobar.</span></div>`
    : yaRecibida(p) ? `<div class="aviso aviso--aviso">${icono("alerta")}<span>Ya hay un radicado de Medicina Laboral o un correo recibido con la misma solicitud. Revíselo antes de aprobar.</span></div>` : "";
  const lista = (titulo, cosas, vacio = "") => cosas.length ? `<div class="pqrd__grupo"><span class="rotulo">${titulo}</span><p>${cosas.map(esc).join(", ")}</p></div>` : vacio;
  const relacionados = o.relacionados.filter(x => !p.duplicados.some(d => d.numero === x.numero));
  app.innerHTML = `${c.resultado.analisis ? resumenCaso(c, datos, botonPaso(c.id, "recepcion", "Ver el radicado de PQRD")) : ""}
    <div class="aviso aviso--${nivel} aviso--grande">${icono(ic)}<span><b>Propuesta: ${esc(p.texto)}.</b><br>${porque}</span></div>
    ${recibida}
    <div class="rejilla rejilla--pqrd">
      <section class="tarjeta pqrd"><div class="tarjeta__cabeza"><h2>${icono("alerta")}Ya recibido</h2></div>
        ${p.duplicados.length || p.correos.length ? `<ul class="pqrd__lista">${p.duplicados.map(radicadoPqrd).join("")}${p.correos.map(correoPqrd).join("")}</ul>`
          : `<p class="vacio">No hay un radicado de Medicina Laboral ni un correo con la misma solicitud.</p>`}
        ${relacionados.length ? `<span class="rotulo">Otros radicados del mismo afectado</span><ul class="pqrd__lista">${relacionados.map(radicadoPqrd).join("")}</ul>` : ""}</section>
      <section class="tarjeta pqrd"><div class="tarjeta__cabeza"><h2>${icono("formulario")}Frente al prellenado de PQRD</h2></div>
        ${p.cambios.length ? `<span class="rotulo">Corregidos</span><ul class="pqrd__lista">${p.cambios.map(x => cambioPqrd(x, "flecha")).join("")}</ul>` : ""}
        ${(p.diferencias || []).length ? `<span class="rotulo">Los documentos dicen otra cosa: elija en Datos</span><ul class="pqrd__lista">${p.diferencias.map(x => cambioPqrd(x, "comillas")).join("")}</ul>` : ""}
        ${lista("Confirmados con los documentos", p.confirmados)}${lista("Completados", p.completados)}
        ${lista("Faltan", p.faltantes, `<p class="nota">${icono("check")}No falta ningún dato.</p>`)}</section>
    </div>
    <div class="aviso aviso--info">${icono("info")}<span>La reclasificación se aprueba o se rechaza en el gestor documental, en el radicado ${esc(o.numero_pqrd)}. Esta pantalla no la cambia.</span></div>`;
}

async function procesar(casoId, boton, despuesDe = "") {
  if (estado.pidiendo) return;
  estado.pidiendo = true;
  const antes = boton.innerHTML;
  boton.disabled = true;
  boton.innerHTML = `<span class="cargando">Trayendo el correo…</span>`;
  try {
    const r = await api(`/api/procesar/${casoId}${despuesDe ? `?despues_de=${encodeURIComponent(despuesDe)}` : ""}`, { method: "POST" });
    if (!r.corrida) { boton.innerHTML = `<span class="cargando">En turno…</span>`; refrescarBandeja(true); return; }
    ir(`#/caso/${r.corrida}/recepcion`);
  } catch (e) {
    boton.disabled = false;
    boton.innerHTML = antes;
    avisar("No se pudo procesar", e.message.startsWith("respuesta") ? "No se pudo iniciar el procesamiento." : e.message);
  } finally {
    estado.pidiendo = false;
  }
}

async function cargarCorrida(id) {
  if (estado.corridas[id] || estado.sondeos[id]) return;
  estado.sondeos[id] = true;
  try {
    estado.corridas[id] = await api(`/api/corridas/${id}`);
  } catch (e) {
    setTimeout(() => { if (vistaDe(id)) cargarCorrida(id); }, 1500);
  } finally {
    estado.sondeos[id] = false;
  }
  if (estado.corridas[id] && vistaDe(id)) pintar();
}

function vistaDe(id) {
  const partes = location.hash.replace(/^#\/?/, "").split("/");
  return partes[0] === "caso" && partes[1] === id ? (partes[2] || "recepcion") : null;
}

function leido(c) { return c.resultado || null; }
function documentosLeidos(c) {
  return Object.values((leido(c) || {}).documentos || {}).filter(d => d.id !== "cuerpo" && d.id !== "campos");
}
function textoPagina(p) {
  return (p.fragmentos || []).map(f => f.texto).join("\n\n");
}
function htmlTextoPagina(p) {
  return (p.fragmentos || []).map(f => f.sospechoso ? `<span class="sospechoso">Texto oculto detectado: ${esc(f.texto)}</span>` : esc(f.texto)).join("\n\n");
}

function quien(o) { const de = o.de || {}; return de.nombre || de.correo || "otro remitente"; }
function avisoAsociados(c) {
  const otros = (c.mensaje || {}).asociados || [];
  if (!otros.length) return "";
  const lista = otros.map(o => `${esc(quien(o))} (${fecha(o.recibido)}${o.adjuntos ? `, ${plural(o.adjuntos, "adjunto")}` : ""})`).join("; ");
  return `<div class="aviso aviso--info">${icono("correo")}<span>Este correo también llegó por otra vía: ${lista}. Se analiza y se radica una sola vez, aquí; los anexos que solo traía el otro se sumaron a este.</span></div>`;
}

function vistaRecepcion(c) {
  const r = leido(c);
  if (c.estado === "error") {
    app.innerHTML = `<div class="aviso aviso--alerta">${icono("alerta")}No se pudo terminar. Use Reprocesar.</div>`;
    return;
  }
  const docs = documentosLeidos(c);
  app.innerHTML = `${avisoAsociados(c)}${r && r.reclasificacion ? tarjetaPqrd(r.reclasificacion) : ""}
    ${c.resultado ? `<section class="tarjeta tarjeta--indicadores">${indicadores(c)}
      <button class="boton boton--secundario" ${al("click", "repasar", c.id)}>${icono("lupa")}Ver cómo se analizó</button></section>` : ""}
    <div class="rejilla rejilla--recepcion">
      <div class="pila">${tarjetaCorreo(c.id, r, null, false, true)}${tarjetaSeguridadAnexos(c)}</div>
      <div class="pila">${tarjetaLector(c, docs)}</div>
    </div>`;
  prepararCuerpo(app);
  const vista = estado.lector && estado.lector.id === c.id && docs.some(d => d.id === estado.lector.doc) ? estado.lector : null;
  const principal = docPrincipal(docs);
  if (vista) mostrarPaginaLector(c.id, vista.doc, vista.pagina);
  else if (principal) mostrarPaginaLector(c.id, principal.id, 1);
  if (c.resultado) prepararPaginas(c.id);
}

function docPrincipal(docs) {
  let mejor = null, largo = -1;
  for (const d of docs) {
    const n = d.paginas.reduce((k, p) => k + textoPagina(p).length, 0);
    if (n > largo) { mejor = d; largo = n; }
  }
  return mejor;
}

function tarjetaSeguridadAnexos(c) {
  const r = leido(c);
  const s = (r.presentacion || {}).seguridad || { grupos: [], nivel: "ok", titulo: "Sin riesgos" };
  const adj = (r.correo && r.correo.adjuntos) || [];
  const conAviso = nombre => s.grupos.find(g => g.nivel !== "info" && g.documentos.includes(nombre));
  const conInfo = nombre => s.grupos.find(g => g.nivel === "info" && g.documentos.includes(nombre));
  const filas = adj.length ? adj.map((a, i) => {
    const g = a.bloqueado ? { nivel: "alerta", texto: "Bloqueado por seguridad" } : conAviso(a.nombre);
    const nivel = g ? (g.nivel === "alerta" ? "falta" : "aviso") : "ok";
    const nota = g ? g.texto : (conInfo(a.nombre) || {}).texto || "Sin riesgos";
    return `<li class="chequeo chequeo--${nivel}" data-chequeo="${i}"><span class="chequeo__icono">${icono(nivel === "ok" ? "check" : "alerta")}</span>
      <div class="chequeo__texto"><div class="chequeo__nombre">${esc(a.nombre)}</div>
      <div class="nota">${esc(nota)}</div></div></li>`;
  }).join("") : `<li class="chequeo chequeo--ok"><span class="chequeo__icono">${icono("check")}</span><div class="chequeo__texto"><div class="chequeo__nombre">Mensaje del correo</div><div class="nota">Sin anexos</div></div></li>`;
  const avisos = s.grupos.filter(g => g.nivel !== "info").map(g => `<div class="aviso aviso--${g.nivel === "alerta" ? "falta" : "aviso"}">${icono("info")}<span>${esc(g.resumen || g.texto)}${g.explicacion ? ` · ${esc(g.explicacion)}` : ""}</span></div>`).join("");
  const info = s.grupos.filter(g => g.nivel === "info" && !g.documentos.length).map(g => `<div class="nota">${icono("info")} ${esc(g.resumen || g.texto)}</div>`).join("");
  return `<div class="tarjeta"><div class="tarjeta__cabeza"><h2><span class="circulo">${icono("escudo")}</span>Revisión de seguridad</h2>
      <span class="etiqueta etiqueta--${s.nivel === "ok" ? "ok" : s.nivel === "alerta" ? "falta" : "aviso"}" id="seguridad-estado">${esc(s.titulo)}</span></div>
    <ul class="chequeos">${filas}</ul>${avisos ? `<div class="avisos">${avisos}</div>` : ""}${info}</div>`;
}

function calidadDe(paginas) {
  const lista = paginas.map(p => p.calidad).filter(v => v != null);
  return lista.length ? lista.reduce((a, b) => a + b, 0) / lista.length : null;
}
function tarjetaLector(c, docs) {
  const l = (leido(c).presentacion || {}).lectura || {};
  const seguir = c.resultado ? botonPaso(c.id, "analisis", "Ver los datos") : "";
  if (!docs.length) {
    return `<div class="tarjeta"><div class="tarjeta__cabeza"><h2><span class="circulo">${icono("documento")}</span>Anexos</h2></div>
      <div class="aviso aviso--info">${icono("info")}<span>Sin anexos.</span></div>
      ${seguir}</div>`;
  }
  const pestanas = docs.map(d => {
    const mini = d.paginas.find(p => p.miniatura);
    const dentro = docs.filter(x => x.id.startsWith(d.id + ":")).length;
    const escaneadas = d.paginas.filter(p => p.es_imagen).length;
    return `<button class="pestana" data-doc="${d.id}" ${al("click", "mostrarPaginaLector", c.id, d.id, 1)}>
      <span class="pestana__mini">${mini ? `<img ${img(`/api/corridas/${c.id}/imagen/${mini.miniatura}`)} alt="">` : tipoAdjunto(d.mime)}</span>
      <span class="pestana__texto"><span class="pestana__nombre">${esc(d.nombre)}</span>
        <span class="pestana__estado"><span class="pestana__hecho">${icono("check")}${dentro && !d.paginas.length ? `${plural(dentro, "documento", "documentos")} adentro` : pags(d.paginas.length)}${escaneadas ? ` · ${plural(escaneadas, "escaneada", "escaneadas")}` : ""}${calidadDe(d.paginas) == null ? "" : ` · lectura <b>${pct(calidadDe(d.paginas))}</b>`}</span></span></span></button>`;
  }).join("");
  const avisos = [];
  if (l.dudosas) avisos.push(`${l.dudosas} ${l.dudosas === 1 ? "pág. borrosa" : "págs. borrosas"}: compare los datos con el documento`);
  if ((l.no_leidos || []).length) avisos.push(`${esc(l.no_leidos.join(", "))}: no se ${l.no_leidos.length === 1 ? "leyó completo" : "leyeron completos"}`);
  if (l.firma) avisos.push(esc(l.firma.documento ? `${l.firma.texto} en ${l.firma.documento}` : l.firma.texto));
  return `<div class="tarjeta lector"><div class="tarjeta__cabeza"><h2><span class="circulo">${icono("documento")}</span>Anexos</h2>
      ${seguir}</div>
    <div class="pestanas">${pestanas}</div>
    <div class="lector__cuerpo" id="lector"></div>
    <div class="lector__pie">
      <div class="lector__cifras"><span class="lector__cifra"><strong>${l.paginas || 0}</strong> ${l.paginas === 1 ? "pág." : "págs."}</span>
        <span class="lector__cifra"><strong>${l.imagen || 0}</strong> ${l.imagen === 1 ? "escaneada" : "escaneadas"}</span></div>
      ${avisos.length ? `<div class="nota">${avisos.join(" · ")}</div>` : ""}</div></div>`;
}

function mostrarPaginaLector(id, docId, numero) {
  const c = estado.corridas[id];
  const caja = document.getElementById("lector");
  if (!c || !caja) return null;
  const d = leido(c).documentos[docId];
  if (!d || !d.paginas.length) return null;
  const p = d.paginas.find(x => x.numero === numero) || d.paginas[0];
  estado.lector = { id, doc: docId, pagina: p.numero };
  document.querySelectorAll(".pestana").forEach(b => b.classList.toggle("pestana--activa", b.dataset.doc === docId));
  const abierta = document.querySelector(".lector .pestana--activa"), fila = abierta && abierta.parentElement;
  if (fila) {                                    // la del documento abierto siempre a la vista
    const a = abierta.getBoundingClientRect(), f = fila.getBoundingClientRect();
    if (a.left < f.left || a.right > f.right) fila.scrollLeft += a.left - f.left - 8;
  }
  const metodo = p.es_imagen ? `<span class="metodo metodo--ocr">${icono("lupa")}Escaneada</span>` : `<span class="metodo">${icono("documento")}Texto</span>`;
  const tiras = d.paginas.length > 1 ? `<div class="tira">${d.paginas.map(x => `<button class="tira__pag ${x.numero === p.numero ? "tira__pag--activa" : ""}" ${al("click", "mostrarPaginaLector", id, docId, x.numero)}>${x.miniatura ? `<img loading="lazy" ${img(`/api/corridas/${id}/imagen/${x.miniatura}`)} alt="">` : ""}<span>${x.numero}</span></button>`).join("")}</div>` : "";
  caja.innerHTML = `<div class="lector__hoja">
      <div class="lector__meta">${metodo}<span class="nota">Pág. ${p.numero} de ${d.paginas.length}${p.calidad != null ? ` · lectura ${pct(p.calidad)}` : ""}</span></div>
      <div class="escaner">${p.imagen ? `<img ${img(`/api/corridas/${id}/imagen/${p.imagen}`)} alt="Página ${p.numero} de ${esc(d.nombre)}" ${al("click", "abrirVisor", id, docId, p.numero)}>` : `${tablaHoja(textoPagina(p)) ? `<div class="hoja-tabla">${tablaHoja(textoPagina(p))}</div>` : `<div class="escaner__sin">${tipoAdjunto(d.mime)}</div>`}`}</div>
      ${tiras}</div>
    <div class="lector__texto"><div class="rotulo">Texto de la página</div>
      <div class="texto-leido texto-leido--lector" id="lector-texto">${htmlTextoPagina(p) || '<span class="vacio">La página no tiene texto</span>'}</div></div>`;
  return p;
}

function tarjetaEnLectura(m) {
  if (!m) return "";
  const de = m.de || {};
  return `<article class="tarjeta correo" aria-label="Correo recibido">
    <div class="tarjeta__cabeza"><h2>${icono("correo")}Correo recibido</h2><span class="tarjeta__nota">${fecha(m.recibido)}</span></div>
    ${m.asunto ? `<div class="correo__asunto">${esc(m.asunto)}</div>` : `<span class="correo__sin-asunto">Sin asunto</span>`}
    <div class="correo__cabecera"><span class="avatar" aria-hidden="true">${iniciales(de.nombre || de.correo)}</span>
      <dl class="ficha correo__ficha"><dt>De</dt><dd><strong>${esc(de.nombre || de.correo || "")}</strong>${de.correo && de.correo !== de.nombre ? ` <span class="nota">&lt;${esc(de.correo)}&gt;</span>` : ""}</dd></dl></div>
    ${(m.adjuntos || []).length ? `<p class="nota">${plural(m.adjuntos.length, "adjunto")}: ${m.adjuntos.map(a => esc(a.nombre)).join(", ")}</p>` : ""}
    ${m.extracto ? `<p class="nota">${esc(m.extracto)}</p>` : ""}</article>`;
}

function mensajeBandeja(casoId) {
  const g = estado.general || {};
  return [...(g.bandeja || []), ...((g.reclasificaciones || {}).lista || [])].find(m => m.id === casoId)
    || (Object.values(estado.corridas).find(c => c && c.caso === casoId) || {}).mensaje || null;
}

function tarjetaCorreo(id, r, marcas = null, evidencia = false, compacto = false) {
  const co = r.correo;
  if (!co) return tarjetaMensaje(r.mensaje);
  const de = co.de || {};
  const lista = v => v.map(x => esc(x.nombre && x.nombre !== x.correo ? `${x.nombre} <${x.correo}>` : x.correo)).join(", ");
  const enCuerpo = marcas && marcas.cuerpo, enAsunto = !enCuerpo && marcas && marcas.asunto;
  const asunto = co.asunto ? `<div class="correo__asunto">${marcarPosiciones(co.asunto, enAsunto)}</div>` : `<span class="correo__sin-asunto">Sin asunto</span>`;
  const cuerpo = marcarPosiciones(co.cuerpo || "", enCuerpo);
  const adjuntos = co.adjuntos.map(a => `<button class="adjunto-vista" ${al("click", "abrirVisor", id, a.id, 1)} ${a.bloqueado ? "disabled" : ""} title="Abrir ${esc(a.nombre)}">
      ${a.miniatura ? `<img loading="lazy" ${img(`/api/corridas/${id}/imagen/${a.miniatura}`)} alt="">` : `<span class="adjunto-vista__sin">${tipoAdjunto(a.mime)}</span>`}
      <span class="adjunto-vista__nombre">${esc(a.nombre)}</span>
      <span class="adjunto-vista__meta">${esc(a.tipo || "")}${a.paginas ? ` · ${pags(a.paginas)}` : ""}</span>
      ${a.bloqueado ? `<span class="etiqueta etiqueta--alerta">Bloqueado por seguridad</span>` : a.escaneado ? `<span class="etiqueta etiqueta--info">Escaneado</span>` : ""}
    </button>`).join("");
  const campos = co.campos && co.campos.length ? `<h3>Campos del formulario</h3><dl class="ficha">${co.campos.map(f => `<dt>${esc(f.etiqueta)}</dt><dd>${esc(f.valor)}</dd>`).join("")}</dl>` : "";
  return `<article class="${evidencia ? "correo correo--evidencia" : `tarjeta correo aparece${compacto ? " correo--compacto" : ""}`}" aria-label="Correo recibido">
    ${evidencia ? "" : `<div class="tarjeta__cabeza"><h2>${icono("correo")}${co.formato === "formulario" ? "Solicitud recibida" : "Correo recibido"}</h2>
      <span class="tarjeta__nota">${fecha(co.fecha)}</span></div>`}
    ${asunto}
    <div class="correo__cabecera">
      <span class="avatar" aria-hidden="true">${iniciales(de.nombre || de.correo)}</span>
      <dl class="ficha correo__ficha">
        <dt>De</dt><dd><strong>${esc(de.nombre || de.correo || "")}</strong>${de.correo && de.correo !== de.nombre ? ` <span class="nota">&lt;${esc(de.correo)}&gt;</span>` : ""}</dd>
        ${co.para.length ? `<dt>Para</dt><dd>${lista(co.para)}</dd>` : ""}
        ${co.cc.length ? `<dt>CC</dt><dd>${lista(co.cc)}</dd>` : ""}
        ${evidencia ? `<dt>Fecha</dt><dd>${fecha(co.fecha)}</dd>` : ""}</dl></div>
    ${cuerpo ? `<div class="correo__cuerpo">${cuerpo}</div>${evidencia ? "" : `<button class="enlace-btn correo__mas" hidden ${al("click", "abrirCuerpo", ESTE)}>${icono("abajo")}Ver todo el mensaje</button>`}` : `<p class="vacio">Sin texto en el cuerpo.</p>`}
    ${campos}
    ${!evidencia && compacto && co.adjuntos.length ? `<p class="nota">${icono("clip")} ${plural(co.adjuntos.length, "adjunto")} →</p>` : ""}
    ${!evidencia && !compacto && co.adjuntos.length ? `<div><h3>${plural(co.adjuntos.length, "adjunto")}</h3><div class="adjuntos-vista">${adjuntos}</div></div>` : ""}
  </article>`;
}
function prepararCuerpo(contenedor) {
  contenedor.querySelectorAll(".correo:not(.correo--evidencia) .correo__cuerpo").forEach(cuerpo => {
    const boton = cuerpo.parentElement.querySelector(".correo__mas");
    if (boton && cuerpo.scrollHeight > cuerpo.clientHeight + 8) { cuerpo.classList.add("correo__cuerpo--recortado"); boton.hidden = false; }
  });
}
function abrirCuerpo(boton) {
  const cuerpo = boton.parentElement.querySelector(".correo__cuerpo");
  const abierto = cuerpo.classList.toggle("correo__cuerpo--abierto");
  cuerpo.classList.toggle("correo__cuerpo--recortado", !abierto);
  boton.innerHTML = abierto ? `${icono("abajo")}Ver menos` : `${icono("abajo")}Ver todo el mensaje`;
}

function tarjetaMensaje(m) {
  const campos = m.campos.length ? `<h3>Campos del formulario</h3><dl class="ficha">${m.campos.map(f => `<dt>${esc(f.etiqueta)}</dt><dd>${esc(f.valor)}</dd>`).join("")}</dl>` : "";
  return `<div class="tarjeta"><div class="tarjeta__cabeza"><h2>Mensaje recibido</h2><span class="etiqueta etiqueta--neutra">${esc(m.canal)}</span></div>
    <dl class="ficha"><dt>De</dt><dd>${esc(m.remitente)}</dd><dt>Asunto</dt><dd>${m.asunto ? esc(m.asunto) : '<span class="vacio">Sin asunto</span>'}</dd><dt>Recibido</dt><dd>${fecha(m.recibido_en)}</dd></dl>
    ${m.cuerpo ? `<div class="mensaje__cuerpo">${esc(m.cuerpo)}</div>` : ""}${campos}</div>`;
}

const ANCHO_LADO = window.matchMedia("(min-width: 1200px)");

function documentosDe(c) {
  const r = leido(c), D = r.documentos || {}, co = r.correo;
  const lista = [{ id: "cuerpo", nombre: co && co.formato === "formulario" ? "Solicitud recibida" : "Correo recibido", correo: true, paginas: [{ numero: 1 }] }];
  if (D.campos) lista.push({ id: "campos", nombre: r.reclasificacion ? "Prellenado por PQRD" : "Formulario web", paginas: D.campos.paginas });
  const vistos = new Set(["cuerpo", "campos"]);
  ((co && co.adjuntos) || []).forEach(a => {
    vistos.add(a.id);
    const dentro = Object.values(D).filter(d => d.id.startsWith(a.id + ":"));
    lista.push({ id: a.id, nombre: a.nombre, mime: a.mime, anexo: true, bloqueado: a.bloqueado, dentro: dentro.length, paginas: (D[a.id] || {}).paginas || [] });
    dentro.forEach(d => { vistos.add(d.id); lista.push({ id: d.id, nombre: d.nombre, mime: d.mime, anexo: true, dentroDe: a.nombre, paginas: d.paginas }); });
  });
  Object.values(D).filter(d => !vistos.has(d.id)).forEach(d => lista.push({ id: d.id, nombre: d.nombre, mime: d.mime, anexo: true, bloqueado: d.bloqueado, paginas: d.paginas }));
  for (const [fuente, nombre] of Object.entries(REGISTROS)) {
    const n = datosDelRegistro(c, fuente).length;
    if (n) lista.push({ id: fuente, nombre, registro: true, datos: n, paginas: [] });
  }
  return lista;
}
const REGISTROS = { institucional: "Radicados anteriores", registro_publico: "Registro público" };
function datosDelRegistro(c, fuente) {
  return ((leido(c).analisis || {}).campos || []).filter(f => f.fuente === fuente && f.valor && f.visible);
}
function htmlRegistro(id, c, d, v) {
  const a = c.resultado.analisis, ub = v.dato && v.dato.ub, elegido = ub && ub.documento === d.id ? ub.fila : null;
  const datos = datosDelRegistro(c, d.id), rol = f => /_remitente$/.test(f.campo) ? "remitente" : "afectado";
  return `<div class="registro"><div class="registro__aviso">${icono("info")}<span><b>No viene en el correo</b>: sale ${d.id === "institucional" ? "de radicados anteriores" : "del registro público"} y puede estar desactualizado.</span></div>` +
    [["afectado", "Afectado"], ["remitente", "Quien envía"]].map(([r, titulo]) => {
      const filas = datos.filter(f => rol(f) === r);
      if (!filas.length) return "";
      const [doc, k] = campoPorNombre(a, `documento_${r}`);
      return `<div class="registro__persona"><div class="registro__cabeza"><h3>${titulo}</h3>${doc && doc.valor ? `<span class="nota">Se buscó por <b>${esc(documentoCompuesto(a, r))}</b></span>${doc.respaldo && doc.respaldo.tipo !== "registro" ? botonDato(id, doc, k) : ""}` : ""}</div>
        <dl>${filas.map(f => `<div class="registro__fila ${f.campo === elegido ? "registro__fila--elegida" : ""}"><dt>${esc(f.etiqueta)}</dt><dd>${esc(f.valor_mostrar || f.valor)}${f.respaldo && f.respaldo.tipo === "escrito" ? `<span class="nota">También está escrito en la solicitud</span>` : ""}</dd></div>`).join("")}</dl></div>`;
    }).join("") + `</div>`;
}
function vistaDocs(id) {
  if (!estado.docs[id]) {
    const principal = docPrincipal(documentosLeidos(estado.corridas[id]));
    estado.docs[id] = { doc: principal ? principal.id : "cuerpo", pagina: 1, modo: "pagina", zoom: 1, dato: null, marcas: null, historia: [], busca: "", resultados: [] };
  }
  return estado.docs[id];
}

function moverDocs(id, cambio, recordar = true) {
  const v = vistaDocs(id);
  if (recordar) {
    v.historia.push({ doc: v.doc, pagina: v.pagina, dato: v.dato, marcas: v.marcas });
    if (v.historia.length > 30) v.historia.shift();
  }
  Object.assign(v, cambio);
  refrescarDocs(id);
}
function docsAbrir(id, doc, pagina = 1) {
  const v = vistaDocs(id);
  if (v.doc === doc && v.pagina === pagina && !v.dato) return;
  marcarSeleccion(null);
  moverDocs(id, { doc, pagina, dato: null, marcas: null });
}
function docsPagina(id, paso) {
  const v = vistaDocs(id);
  const d = documentosDe(estado.corridas[id]).find(x => x.id === v.doc);
  const k = d.paginas.findIndex(p => p.numero === v.pagina) + paso;
  if (d.paginas[k]) moverDocs(id, { pagina: d.paginas[k].numero }, false);
}
function docsModo(id, modo) { moverDocs(id, { modo }, false); }
function docsLupa(id) { const v = vistaDocs(id); docsZoom(id, v.zoom > 1 ? 1 - v.zoom : 1); }
function docsZoom(id, paso) { const v = vistaDocs(id); moverDocs(id, { zoom: Math.max(1, Math.min(3, Math.round((v.zoom + paso) * 4) / 4)) }, false); }
function docsQuitar(id) { marcarSeleccion(null); moverDocs(id, { dato: null, marcas: null }); }
function docsVolver(id) {
  const v = vistaDocs(id), antes = v.historia.pop();
  if (!antes) return;
  marcarSeleccion(antes.dato && antes.dato.clave);
  moverDocs(id, antes, false);
}

function abrirVisor(id, documento = null, pagina = 1) {
  if (documento) {
    const v = vistaDocs(id);
    if (v.doc !== documento || v.pagina !== pagina) { marcarSeleccion(null); moverDocs(id, { doc: documento, pagina, dato: null, marcas: null }); }
  }
  const visor = document.getElementById("visor");
  visor.hidden = false;
  document.body.classList.add("con-visor");
  visor.innerHTML = `<div class="visor__caja" role="dialog" aria-modal="true" aria-label="Documentos de la solicitud"><div class="docs docs--amplio" data-docs="${id}"></div></div>`;
  visor.onclick = e => { if (e.target === visor) cerrarVisor(); };
  refrescarDocs(id);
  const cerrar = visor.querySelector(".docs__cerrar");
  if (cerrar) cerrar.focus();
}
function cerrarVisor() {
  const visor = document.getElementById("visor");
  visor.hidden = true;
  visor.innerHTML = "";
  document.body.classList.remove("con-visor");
}
document.addEventListener("keydown", e => {
  if (e.key === "Escape") { if (elegirAbierto) return; cerrarVisor(); cerrarModal(); return; }
  const raiz = document.querySelector("#visor:not([hidden]) [data-docs]");
  if (!raiz || /INPUT|TEXTAREA/.test(e.target.tagName)) return;
  if (e.key === "ArrowRight") docsPagina(raiz.dataset.docs, 1);
  if (e.key === "ArrowLeft") docsPagina(raiz.dataset.docs, -1);
});

function refrescarDocs(id) { document.querySelectorAll(`[data-docs="${id}"]`).forEach(raiz => pintarDocs(raiz, id)); }

function pintarDocs(raiz, id) {
  const c = estado.corridas[id];
  if (!c || !c.resultado) return;
  const amplio = raiz.classList.contains("docs--amplio");
  const docs = documentosDe(c), v = vistaDocs(id);
  const d = docs.find(x => x.id === v.doc) || docs[0];
  const nAnexos = docs.filter(x => x.anexo).length;
  if (!raiz.firstElementChild) {
    const buscar = `<label class="docs__buscar">${icono("lupa")}<input type="search" placeholder="Buscar en el correo y los anexos" aria-label="Buscar en los documentos" ${al("input", "docsBuscar", id, VALOR)}></label>`;
    raiz.innerHTML = `<div class="docs__cabeza">${amplio ? `<h2><span class="circulo">${icono("documento")}</span><span>Documentos de la solicitud<small>El correo${nAnexos ? ` y ${plural(nAnexos, "anexo")}` : ", sin anexos"}</small></span></h2>` : ""}${buscar}
        <div class="docs__acciones"><button class="boton boton--secundario boton--chico docs__volver" ${al("click", "docsVolver", id)}>${icono("izquierda")}Volver</button>
          ${amplio ? `<button class="boton boton--primario boton--chico docs__cerrar" ${al("click", "cerrarVisor")}>${icono("cruz")}Cerrar</button>`
            : `<button class="boton boton--secundario boton--chico" ${al("click", "abrirVisor", id)}>${icono("ampliar")}Ampliar</button>`}</div></div>
      <div class="docs__indice"><div class="docs__lista" role="tablist"></div></div>
      <div class="docs__centro"><div class="docs__dato" aria-live="polite"></div><div class="docs__barra"></div><div class="docs__hoja"></div></div>
      ${amplio ? `<div class="docs__texto"></div>` : ""}`;
    raiz.querySelector("input").value = v.busca;
  }
  raiz.querySelector(".docs__volver").hidden = !v.historia.length;
  pintarListaDocs(raiz, id, docs, d, v);
  raiz.querySelector(".docs__dato").innerHTML = v.dato ? htmlDatoDocs(id, v, docs) : "";

  const k = Math.max(0, d.paginas.findIndex(p => p.numero === v.pagina));
  const p = d.paginas[k];
  const conImagen = !!(p && p.imagen);
  const modo = amplio || !conImagen ? "pagina" : v.modo;
  raiz.querySelector(".docs__barra").innerHTML = `<span class="docs__nombre" title="${esc(d.nombre)}">${icono(d.correo ? "correo" : d.registro ? "base" : "documento")}<strong>${esc(d.nombre)}</strong></span>
    <span class="docs__controles">${d.paginas.length > 1 ? `<span class="docs__pags"><button class="icono-btn" aria-label="Página anterior" ${al("click", "docsPagina", id, -1)} ${k ? "" : "disabled"}>${icono("atras")}</button>
        <span>Página <b>${p.numero}</b> de ${d.paginas.length}</span>
        <button class="icono-btn" aria-label="Página siguiente" ${al("click", "docsPagina", id, 1)} ${k < d.paginas.length - 1 ? "" : "disabled"}>${icono("adelante")}</button></span>` : ""}
      ${conImagen && !amplio ? `<span class="docs__modo"><button class="${modo === "pagina" ? "activo" : ""}" ${al("click", "docsModo", id, "pagina")}>Página</button><button class="${modo === "texto" ? "activo" : ""}" ${al("click", "docsModo", id, "texto")}>Texto leído</button></span>` : ""}
      ${conImagen && modo === "pagina" ? `<span class="docs__zoom"><button class="icono-btn" aria-label="Alejar" ${al("click", "docsZoom", id, -.25)} ${v.zoom > 1 ? "" : "disabled"}>−</button><button class="icono-btn" aria-label="Acercar" ${al("click", "docsZoom", id, .25)} ${v.zoom < 3 ? "" : "disabled"}>+</button></span>` : ""}</span>`;

  const aqui = v.dato && v.dato.ub && v.dato.ub.documento === v.doc && v.dato.ub.pagina === v.pagina;
  const marcas = aqui ? v.marcas : null;
  const hoja = raiz.querySelector(".docs__hoja"), lado = raiz.querySelector(".docs__texto");
  const textoLeido = () => `<div class="texto-leido">${((p && p.fragmentos) || []).map(f => f.sospechoso ? `<span class="sospechoso">Texto oculto detectado: ${esc(f.texto)}</span>`
    : marcarPosiciones(f.texto, marcas && marcas.textos && marcas.textos[f.id])).join("\n\n") || '<span class="vacio">La página no tiene texto</span>'}</div>`;
  const clave = `${v.doc}|${p ? p.numero : 0}|${modo}`;
  if (d.registro) {
    hoja.innerHTML = htmlRegistro(id, c, d, v);
    if (lado) lado.innerHTML = "";
    const fila = hoja.querySelector(".registro__fila--elegida");
    if (fila) fila.scrollIntoView({ block: "nearest" });
  } else if (d.correo) {
    hoja.innerHTML = tarjetaCorreo(id, c.resultado, (marcas && marcas.textos) || null, true);
    if (aqui && v.dato.ub.marca) {
      const fila = hoja.querySelector(v.dato.ub.marca === "de" ? ".correo__ficha dd" : ".correo > dl.ficha");
      if (fila) fila.classList.add("marca-fila");
    } else if (aqui && !hoja.querySelector(v.dato.ub.valor ? "mark.marca-valor" : "mark")) {
      const plano = s => sinTildes(s).replace(/[<>"]/g, " ").replace(/\s+/g, " ").trim();
      const valor = plano(v.dato.ub.valor), cita = plano(v.dato.ub.cita).replace(/^(de|para|cc|asunto|from|to|subject): ?/, "");
      const fila = hoja.querySelector("mark") && !valor ? null : [...hoja.querySelectorAll(".correo__ficha dd, .correo__asunto")].find(x => {
        const texto = plano(x.textContent), nombre = plano((x.querySelector("strong") || x).textContent);
        return (valor && texto.includes(valor)) || (nombre.length > 3 && cita.includes(nombre)) || (cita.length > 5 && texto.includes(cita));
      });
      if (fila) fila.classList.add("marca-fila");
    }
    if (lado) lado.innerHTML = "";
    enfocarTexto(hoja);
  } else if (d.bloqueado) {
    hoja.innerHTML = `<div class="docs__vacio">${icono("escudo")}<span>Bloqueado por seguridad.</span></div>`;
    if (lado) lado.innerHTML = "";
  } else if (!p) {
    hoja.innerHTML = `<div class="docs__vacio">${tipoAdjunto(d.mime)}<span>${d.dentro ? `Trae ${plural(d.dentro, "documento", "documentos")} (${d.dentro === 1 ? "sigue" : "siguen"} en la lista).` : "Sin vista previa."}</span></div>`;
    if (lado) lado.innerHTML = "";
  } else if (conImagen && modo === "pagina") {
    if (hoja.dataset.clave !== clave || !hoja.querySelector("img")) {
      hoja.innerHTML = `<div class="hoja"><div class="hoja__lienzo"><img ${img(`/api/corridas/${id}/imagen/${p.imagen}`)} alt="Página ${p.numero} de ${esc(d.nombre)}" ${amplio ? al("click", "docsLupa", id) : al("click", "abrirVisor", id, d.id, p.numero)}></div></div>`;
    }
    const lienzo = hoja.querySelector(".hoja__lienzo");
    lienzo.style.width = `${v.zoom * 100}%`;
    dibujarMarcas(lienzo, marcas);
    if (lado) { lado.innerHTML = `<div class="rotulo">Texto de la página</div>${textoLeido()}`; enfocarTexto(lado); }
  } else {
    hoja.innerHTML = textoLeido();
    if (lado) lado.innerHTML = "";
    enfocarTexto(hoja);
  }
  hoja.dataset.clave = clave;
}

function pintarListaDocs(raiz, id, docs, actual, v) {
  const lista = raiz.querySelector(".docs__lista");
  if (v.busca.trim().length > 1) {
    lista.classList.add("docs__lista--busqueda");
    lista.innerHTML = v.resultados.length ? v.resultados.map((x, k) => `<button class="docs__hallado" ${al("click", "docsIrHallado", id, k)}><strong>${esc(x.nombre)}${x.paginas > 1 ? ` · página ${x.pagina}` : ""}</strong>
        ${x.texto ? `<span>${esc(x.antes)}<mark class="marca-valor">${esc(x.texto)}</mark>${esc(x.despues)}</span>` : ""}</button>`).join("")
      : `<span class="vacio">Sin resultados</span>`;
    return;
  }
  lista.classList.remove("docs__lista--busqueda");
  const citados = new Map();
  ((estado.corridas[id].resultado.analisis || {}).campos || []).forEach(f => {
    if (f.visible && f.cita && f.ubicacion) citados.set(f.ubicacion.documento, (citados.get(f.ubicacion.documento) || 0) + 1);
  });
  lista.innerHTML = docs.map(x => {
    const mini = x.paginas.find(p => p.miniatura), n = citados.get(x.id);
    const meta = x.registro ? `<b>${plural(x.datos, "dato")}</b>` : x.correo ? "Mensaje" : x.bloqueado ? "Bloqueado" : x.paginas.length ? plural(x.paginas.length, "página") : x.dentro ? plural(x.dentro, "documento") : "Sin vista";
    return `<button class="pestana ${x.registro ? "pestana--registro" : ""} ${x.id === actual.id ? "pestana--activa" : ""}" role="tab" aria-selected="${x.id === actual.id}" title="${esc(x.nombre)}${x.dentroDe ? ` (viene dentro de ${esc(x.dentroDe)})` : ""}" ${al("click", "docsAbrir", id, x.id, 1)}>
      <span class="pestana__mini">${mini ? `<img loading="lazy" ${img(`/api/corridas/${id}/imagen/${mini.miniatura}`)} alt="">` : x.correo || x.registro || x.id === "campos" ? icono(x.correo ? "correo" : x.registro ? "base" : "formulario") : tipoAdjunto(x.mime)}</span>
      <span class="pestana__texto"><span class="pestana__nombre">${esc(x.correo ? "Correo" : x.nombre)}</span><span class="pestana__estado">${n ? `<b>${plural(n, "dato")}</b>` : meta}</span></span></button>`;
  }).join("");
  if (lista.dataset.actual !== actual.id) {
    lista.dataset.actual = actual.id;
    const activa = lista.querySelector(".pestana--activa");
    if (activa) {
      lista.scrollLeft = Math.max(0, activa.offsetLeft - lista.offsetLeft - 40);
      lista.scrollTop = Math.max(0, activa.offsetTop - lista.offsetTop - 80);
    }
  }
}

function htmlDatoDocs(id, v, docs) {
  const x = v.dato, ub = x.ub;
  const cerrar = `<button class="icono-btn" aria-label="Quitar el resaltado" title="Quitar el resaltado" ${al("click", "docsQuitar", id)}>${icono("cruz")}</button>`;
  const cabeza = `<div class="docs__dato-cabeza"><span class="rotulo">${x.busqueda ? "Búsqueda" : esc(x.etiqueta)}</span>${x.estado ? chipEstado(x.estado) : ""}${cerrar}</div>
    <div class="docs__dato-valor">${x.valor ? esc(x.valor) : '<span class="vacio">Sin valor</span>'}</div>`;
  if (!ub) return cabeza + `<div class="docs__dato-donde docs__dato-donde--sin">${icono("info")}<span>${esc(x.nota)}</span></div>`;
  const d = docs.find(y => y.id === ub.documento) || {};
  const archivo = d.correo ? "el <b>correo</b>" : d.id === "campos" ? "el <b>formulario web</b>" : `<b>${esc(d.nombre || ub.nombre || "")}</b>${d.paginas && d.paginas.length > 1 ? `, pág. <b>${ub.pagina}</b>` : ""}`;
  const lugar = ub.tipo === "registro" ? `Viene de <b>${esc((d.nombre || ub.nombre || "").replace(/^R/, "r"))}</b>`
    : ub.tipo === "deducido" ? `Deducido de «${esc(ub.resaltado)}»`
    : ub.tipo === "entendido" ? "Se entiende de la frase resaltada" : `En ${archivo}`;
  const fuera = v.doc !== ub.documento || v.pagina !== ub.pagina;
  const sinMarca = !fuera && v.marcas && v.marcas.estado === "no_ubicada" && ub.cita;
  return cabeza + `<div class="docs__dato-donde">${icono(ub.tipo === "registro" ? "base" : ub.tipo === "deducido" ? "regla" : "marcador")}<span>${lugar}.${x.nota ? ` ${esc(x.nota)}` : ""}</span>
      ${fuera ? `<button class="enlace-btn" ${al("click", "docsAlDato", id)}>Ir al dato</button>` : ""}</div>
    ${ub.cita && !x.busqueda ? `<div class="docs__dato-frase">${fraseConValor(ub.cita, ub.valor)}</div>` : ""}
    ${x.revisar ? `<div class="docs__dato-revisar">${icono("alerta")}<span>${/^Sugerido/.test(x.revisar) ? esc(x.revisar) : `Confirme: ${esc(minuscula(x.revisar))}`}</span></div>` : x.otro ? `<div class="docs__dato-revisar">${icono("alerta")}<span>${esc(x.otro)}</span></div>` : ""}
    ${!fuera && !v.marcas && ub.cita ? `<div class="nota"><span class="cargando">Buscando…</span></div>` : ""}
    ${sinMarca ? `<div class="nota">${Object.keys(v.marcas.textos || {}).length ? "Resaltado en el texto de la página." : "No se pudo resaltar: está en varias líneas."}</div>` : ""}`;
}
function docsAlDato(id) { const ub = vistaDocs(id).dato.ub; moverDocs(id, { doc: ub.documento, pagina: ub.pagina }, false); }

function docsBuscar(id, texto) {
  const v = vistaDocs(id), q = sinTildes(texto).trim();
  v.busca = texto;
  v.resultados = [];
  if (q.length > 1) {
    const docs = documentosDe(estado.corridas[id]), D = estado.corridas[id].resultado.documentos || {};
    for (const d of docs) if (sinTildes(d.nombre).includes(q)) v.resultados.push({ doc: d.id, nombre: d.nombre, pagina: 1, paginas: 1, texto: "" });
    const patron = new RegExp(/^[\d.\s,-]{4,}$/.test(q) ? q.replace(/\D/g, "").split("").join("[.\\s,-]?") : q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+"), "g");
    for (const d of docs) for (const p of ((D[d.id] || {}).paginas || [])) for (const f of p.fragmentos || []) {
      if (f.sospechoso) continue;
      const plano = sinTildes(f.texto);
      patron.lastIndex = 0;
      const m = patron.exec(plano);
      if (!m || v.resultados.length >= 40) continue;
      const real = plano.length === f.texto.length ? f.texto : plano, a = m.index, b = a + m[0].length;
      v.resultados.push({ doc: d.id, nombre: d.nombre, pagina: p.numero, paginas: d.paginas.length, texto: real.slice(a, b),
        antes: (a > 30 ? "…" : "") + real.slice(Math.max(0, a - 30), a), despues: real.slice(b, b + 40) + (b + 40 < real.length ? "…" : "") });
    }
  }
  refrescarDocs(id);
}
function docsIrHallado(id, k) {
  const x = vistaDocs(id).resultados[k];
  if (!x.texto) { docsAbrir(id, x.doc, 1); return; }
  marcarSeleccion(null);
  verEnDocumento(id, { etiqueta: "Búsqueda", valor: x.texto, busqueda: true, nota: "", ub: { documento: x.doc, nombre: x.nombre, pagina: x.pagina, cita: x.texto, valor: x.texto } });
}

async function verEnDocumento(id, dato, recordar = true) {
  const ub = dato.ub, vista = vistaDocs(id);
  if (vista.modoAutomatico) { vista.modo = "pagina"; vista.modoAutomatico = false; }
  moverDocs(id, ub ? { doc: ub.documento, pagina: ub.pagina, dato, marcas: null } : { dato, marcas: null }, recordar);
  if (!ub || ub.tipo === "registro" || (!ub.cita && !ub.valor)) return;
  const marcas = await ubicarDato(id, ub, ub.pagina);
  const v = vistaDocs(id);
  if (v.dato !== dato) return;
  v.marcas = marcas;
  if (marcas && marcas.estado === "no_ubicada" && Object.keys(marcas.textos || {}).length && v.modo === "pagina") { v.modo = "texto"; v.modoAutomatico = true; }
  refrescarDocs(id);
}

async function prepararPaginas(id) {
  const c = estado.corridas[id], v = vistaDocs(id);
  if (v.preparadas) return;
  v.preparadas = true;
  const a = c.resultado.analisis || {}, paginas = new Map();
  (a.campos || []).map(f => f.respaldo).filter(r => r && r.cita && r.documento !== "cuerpo" && r.documento !== "campos")
    .forEach(r => { const k = `${r.documento}|${r.pagina}`; if (!paginas.has(k)) paginas.set(k, r); });
  for (const r of [...paginas.values()].slice(0, 12)) await ubicarDato(id, r, r.pagina);
}

async function ubicarDato(id, ub, pagina) {
  const q = new URLSearchParams({ documento: ub.documento, pagina, cita: ub.cita || "" });
  if (ub.valor) q.set("valor", ub.valor);
  if (ub.mostrado) q.set("mostrado", ub.mostrado);
  try { return await api(`/api/corridas/${id}/cita?${q}`); } catch (e) { return { estado: "no_ubicada", textos: {} }; }
}

function dibujarMarcas(lienzo, r) {
  lienzo.querySelectorAll(".hoja__marca").forEach(e => e.remove());
  const dibujar = (cajas, clase) => {
    for (const [x0, y0, x1, y1] of cajas || []) {
      const m = document.createElement("div");
      m.className = clase;
      Object.assign(m.style, { left: `${x0 * 100}%`, top: `${y0 * 100}%`, width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%` });
      lienzo.appendChild(m);
    }
  };
  if (!r) return;
  dibujar(r.cita, "hoja__marca hoja__marca--cita");
  dibujar(r.valor, "hoja__marca hoja__marca--valor");
  const img = lienzo.querySelector("img"), hoja = lienzo.closest(".hoja");
  if (img.complete && img.naturalHeight) enfocarMarca(hoja); else img.onload = () => enfocarMarca(hoja);
  if (observadorHoja) observadorHoja.observe(lienzo);
}
const observadorHoja = typeof ResizeObserver !== "undefined" ? new ResizeObserver(entradas => {
  for (const e of entradas) enfocarMarca(e.target.closest(".hoja"));
}) : null;
function enfocarMarca(hoja) {
  const marca = hoja && (hoja.querySelector(".hoja__marca--valor") || hoja.querySelector(".hoja__marca"));
  if (!marca) return;
  hoja.scrollTop = Math.max(0, marca.offsetTop - hoja.clientHeight / 3);
  hoja.scrollLeft = Math.max(0, marca.offsetLeft - hoja.clientWidth / 3);
}
function enfocarTexto(contenedor) {
  const marca = contenedor.querySelector("mark.marca-valor") || contenedor.querySelector("mark.marca-cita");
  for (let caja = marca && marca.parentElement; caja && contenedor.contains(caja); caja = caja.parentElement) {
    if (caja.scrollHeight > caja.clientHeight + 4) caja.scrollTop = Math.max(0, caja.scrollTop + marca.getBoundingClientRect().top - caja.getBoundingClientRect().top - 60);
  }
}

function marcarSeleccion(clave) {
  document.querySelectorAll(".dato--activo").forEach(e => e.classList.remove("dato--activo"));
  document.querySelectorAll(".enlace-btn--activa").forEach(e => e.classList.remove("enlace-btn--activa"));
  if (!clave) return;
  document.querySelectorAll(`[data-boton="${clave}"]`).forEach(e => e.classList.add("enlace-btn--activa"));
  if (clave.startsWith("campo-")) document.querySelectorAll(`[data-campo="${clave.slice(6)}"]`).forEach(e => e.classList.add("dato--activo"));
}

function datoDeClave(c, clave) {
  const a = c.resultado.analisis, k = Number(clave.split("-")[1]);
  if (clave.startsWith("clasificacion-")) {
    const e = a.tipo.evidencias[k];
    return { clave, etiqueta: "Tipo de trámite", valor: `${a.tipo.nombre}${a.tipo.subtipo ? ` · ${a.tipo.subtipo}` : ""}`,
      nota: e.ubicacion ? "" : "Frase no ubicada.",
      ub: e.ubicacion ? { ...e.ubicacion, pagina: e.ubicacion.pagina || 1, cita: e.cita, tipo: "entendido" } : null };
  }
  const f = a.campos[k], e = f.estado || {}, r = f.respaldo;
  const dato = { clave, etiqueta: f.etiqueta, valor: f.valor ? f.valor_mostrar || f.valor : "", estado: e, revisar: e.codigo === "revisar" && f.valor ? e.linea : "", otro: traeOtro(f) };
  if (!r) return { ...dato, ub: null, nota: f.valor ? "No está en el correo." : e.codigo === "revisar" ? `${e.linea}. Opcional.` : "Complételo." };
  const ub = { ...r };
  if (r.marca === "campos" && (c.resultado.documentos || {}).campos) ub.documento = "campos";
  return { ...dato, nota: r.nota, ub };
}
function seleccionar(id, clave, manual = true) {
  const c = estado.corridas[id];
  estado.seleccion[id] = clave;
  marcarSeleccion(clave);
  const listo = verEnDocumento(id, datoDeClave(c, clave), manual);
  if (manual && !(ANCHO_LADO.matches && app.querySelector("[data-docs]"))) abrirVisor(id);
  return listo;
}
function verCita(id, i) { seleccionar(id, `campo-${i}`); }
function abrirPagina(id, doc, n) {
  if (ANCHO_LADO.matches && app.querySelector("[data-docs]")) docsAbrir(id, doc, n); else abrirVisor(id, doc, n);
}

function campoPorNombre(a, nombre) {
  const i = a.campos.findIndex(f => f.campo === nombre);
  return i >= 0 ? [a.campos[i], i] : [null, -1];
}
function botonDato(id, f, i) {
  if (!f.respaldo) return "";
  const r = f.respaldo, enCorreo = r.documento === "cuerpo";
  const [icon, texto] = r.tipo === "registro" ? ["base", r.documento === "institucional" ? "Ver radicados anteriores" : "Ver en el registro"] : r.tipo === "deducido" ? ["regla", "Ver de qué se deduce"]
    : r.tipo === "entendido" ? ["comillas", "Ver la frase"] : r.tipo === "formulario" || r.documento === "campos" ? ["formulario", "Ver en el formulario"]
    : enCorreo ? ["correo", "Ver en el correo"] : ["documento", "Ver en el documento"];
  return `<button class="enlace-btn" data-boton="campo-${i}" ${al("click", "verCita", id, i)}>${icono(icon)}${texto}</button>`;
}

function documentoCompuesto(a, rol) {
  const [tipo] = campoPorNombre(a, `tipo_documento_${rol}`);
  const [num] = campoPorNombre(a, `documento_${rol}`);
  return num && num.valor ? `${tipo && tipo.valor ? tipo.valor_mostrar + " " : ""}${num.valor_mostrar}` : null;
}

function sinTildes(t) { return String(t || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase(); }
function fraseConValor(cita, valor) {
  let texto = String(cita || "").replace(/\s+/g, " ").trim();
  const v = String(valor || "").trim();
  let i = v ? sinTildes(texto).indexOf(sinTildes(v)) : -1;
  let largo = v.length;
  if (i < 0 && /^\d{5,}$/.test(v)) {
    const m = new RegExp(v.split("").join("[.\\s,-]?")).exec(texto);
    if (m) { i = m.index; largo = m[0].length; }
  }
  if (texto.length > 220) {
    const centro = i >= 0 ? i : 0;
    const desde = Math.max(0, centro - 80);
    const recorte = texto.slice(desde, desde + 220);
    texto = (desde ? "…" : "") + recorte + (desde + 220 < texto.length ? "…" : "");
    i = i >= 0 ? i - desde + (desde ? 1 : 0) : -1;
  }
  if (i < 0 || i + largo > texto.length) return `«${esc(texto)}»`;
  return `«${esc(texto.slice(0, i))}<mark class="marca-valor">${esc(texto.slice(i, i + largo))}</mark>${esc(texto.slice(i + largo))}»`;
}
function origenDato(f) {
  const r = f.respaldo, e = f.estado || {};
  if (!f.valor) return ["cruz", e.rotulo || "Falta"];
  if (!r) return [ICONO_ESTADO[e.codigo] || "info", e.codigo === "revisar" ? "Sin frase que lo respalde" : e.rotulo || ""];
  if (r.tipo === "registro") return ["base", REGISTROS[r.documento] || "Registro"];
  if (r.tipo === "deducido") return ["regla", "Deducido"];
  if (r.tipo === "formulario" || r.documento === "campos") return ["formulario", e.codigo === "prellenado" ? "Prellenado por PQRD" : "Formulario web"];
  if (r.documento === "cuerpo") return ["correo", "Correo"];
  return ["documento", `${r.nombre || "Anexo"}${r.pagina > 1 ? `, pág. ${r.pagina}` : ""}`];
}
function etiquetaCorta(f) {
  const t = f.etiqueta.replace(/\s+(de quien envía|del afectado|de la persona afectada|afectado)$/i, "");
  return t[0].toUpperCase() + t.slice(1);
}
function juntarCeldas(lista) {
  const de = n => lista.find(([f]) => f.campo.startsWith(n + "_") && !/^(tipo_remitente)$/.test(f.campo));
  const listo = x => x && x[0].valor && !["falta", "revisar", "prellenado"].includes((x[0].estado || {}).codigo);
  const lado = x => { const r = x[0].respaldo || {}; return r.tipo === "registro" ? r.documento : "solicitud"; };
  const fuera = new Set(), cambio = new Map();
  const tipo = de("tipo_documento"), num = de("documento");
  if (listo(tipo) && listo(num) && lado(tipo) === lado(num)) {
    fuera.add(tipo[1]); cambio.set(num[1], { valor_mostrar: `${tipo[0].valor_mostrar} ${num[0].valor_mostrar}` });
  }
  const lugar = ["municipio", "departamento", "pais"].map(de);
  if (lugar.every(listo) && new Set(lugar.map(lado)).size === 1) {
    const nombres = [...new Set(lugar.map(x => x[0].valor_mostrar.replace(/\s*\(\d+\)$/, "")))];
    lugar.slice(1).forEach(x => fuera.add(x[1]));
    cambio.set(lugar[0][1], { etiqueta: "Ubicación", valor_mostrar: nombres.join(", ") });
  }
  return lista.filter(([, i]) => !fuera.has(i)).map(([f, i]) => [cambio.has(i) ? { ...f, ...cambio.get(i) } : f, i]);
}
const NO_ESTA = "No está en la solicitud";
function traeOtro(f) {
  const otro = ((f.estado || {}).linea || "").match(/La solicitud trae otro: (.+)$/);
  return f.valor && otro ? `La solicitud trae: ${otro[1]}` : "";
}
function celdaDato(id, f, i) {
  const e = f.estado || {}, [icon, texto] = origenDato(f);
  const motivo = e.codigo === "revisar" || e.codigo === "falta" && e.linea !== NO_ESTA ? e.linea
    : f.valor && f.valido === false ? "Formato no válido" : traeOtro(f);
  const confianza = f.valor && f.confianza != null ? `<b class="porciento ${f.confianza < metas(estado.corridas[id]).dato ? "porciento--bajo" : ""}" title="Seguridad del dato">${pct(f.confianza)}</b>` : "";
  return `<button type="button" class="celda celda--${esc(e.nivel)}" data-campo="${i}" ${al("click", "verCita", id, i)} ${f.valor || e.linea ? `title="${esc(limpio(e.linea || texto))}"` : ""}>
    <span class="celda__nombre">${esc(etiquetaCorta(f))}${f.obligatorio ? '<span class="ob" title="Obligatorio">*</span>' : ""}</span>
    <span class="celda__valor">${f.valor ? esc(f.valor_mostrar).replace("@", "<wbr>@") : e.codigo === "falta" ? "Falta" : "Sin dato"}</span>
    ${f.valor ? `<span class="celda__origen">${icono(icon)}<span>${esc(texto)}</span>${confianza}</span>` : ""}
    ${motivo ? `<span class="celda__motivo">${icono("alerta")}<span>${esc(limpio(motivo))}</span></span>` : ""}</button>`;
}

function resumenCaso(c, datos, boton) {
  const a = c.resultado.analisis, t = a.tipo, id = c.id;
  const bloque = (titulo, valor, detalle, i) => `<div class="resumen__bloque"><span class="rotulo">${titulo}</span>
      ${i >= 0 && valor ? `<button type="button" class="resumen__valor resumen__valor--abre" ${al("click", "verCita", id, i)}>${esc(valor)}</button>` : `<span class="resumen__valor ${valor ? "" : "resumen__valor--falta"}">${esc(valor || "Falta")}</span>`}
      ${detalle ? `<span class="nota">${esc(detalle)}</span>` : ""}</div>`;
  const persona = (titulo, rol) => {
    const [n, i] = campoPorNombre(a, `nombre_${rol}`), [calidad] = campoPorNombre(a, `tipo_${rol}`);
    return bloque(titulo, n && n.valor_mostrar, [documentoCompuesto(a, rol) || "Sin documento", calidad && calidad.valor ? calidad.valor_mostrar : ""].filter(Boolean).join(" · "), i);
  };
  const pendientes = a.campos.map((f, i) => [f, i]).filter(([f]) => ["falta", "revisar", "prellenado"].includes((f.estado || {}).codigo));
  const listos = Math.max(0, datos.total - datos.atencion);
  const pr = c.resultado.presentacion || {};
  const frase = t && t.evidencias.length ? a.campos.findIndex(f => f.campo === "tipo_tramite" && f.respaldo) : -1;
  const otraArea = pr.no_corresponde && pr.tramite !== "Medicina Laboral";
  const cierre = c.radicacion && c.radicacion.estado === "cerrado" ? avisoCierre(c.radicacion) : "";
  return `${cierre || (pr.no_corresponde ? avisoArea(pr.no_corresponde) : "")}<section class="tarjeta resumen" aria-label="Resumen del caso">
    <div class="resumen__clasificacion">${bloque("Trámite", pr.tramite || (t && t.nombre), otraArea ? pr.no_corresponde.replace(/^.*? — /, "") : "", frase)}
      ${otraArea ? "" : bloque("Tipo de solicitud", tipoPropuesto(pr) || (t && t.subtipo), "", -1)}</div>
    ${persona("Quien envía", "remitente")}
    ${persona("Afectado", "afectado")}
    <div class="resumen__bloque resumen__estado"><span class="resumen__cuenta"><b>${listos} de ${datos.total}</b> listos</span>
      ${barraCategorias(datos.categorias, false)}
      ${boton}</div>
    ${indicadores(c)}
    ${pendientesPorPersona(id, a, pendientes)}
  </section>`;
}
function pendientesPorPersona(id, a, pendientes) {
  const fila = (titulo, lista) => {
    const grupos = ["remitente", "afectado", "tramite"].map(g => [g, lista.filter(([f]) => f.grupo === g)]).filter(([, l]) => l.length);
    return grupos.length ? `<div class="resumen__pendientes"><span class="rotulo">${titulo}</span>${grupos.map(([g, l]) => `<span class="pendientes__grupo"><b>${esc(a.grupos[g] || "")}:</b>${l.map(([f, i]) =>
      `<button type="button" class="pendiente-btn pendiente-btn--${esc(f.estado.nivel)}" ${al("click", "irADato", id, i)} title="${esc(limpio(f.estado.linea))}">${esc(etiquetaCorta(f))}</button>`).join("")}</span>`).join("")}</div>` : "";
  };
  return fila("Faltan", pendientes.filter(([f]) => f.estado.codigo === "falta")) + fila("Confirmar", pendientes.filter(([f]) => f.estado.codigo !== "falta"));
}
function irADato(id, i) {
  verCita(id, i);
  const celda = app.querySelector(`.celda[data-campo="${i}"]`);
  if (celda) celda.scrollIntoView({ block: "center" });
}

function vistaAnalisis(c) {
  const r = c.resultado;
  if (!r || !r.analisis) { app.innerHTML = `<div class="tarjeta"><span class="cargando">Esperando los datos…</span></div>`; return; }
  const a = r.analisis, t = a.tipo, p = r.presentacion || {}, id = c.id;
  const datos = p.datos || { categorias: [], total: 0, atencion: 0 };
  const rz = p.razonamiento || { explicacion: "", descartes: [], consultas: [] };
  const [tramite] = campoPorNombre(a, "tipo_tramite");
  const duda = tramite && (tramite.estado || {}).codigo === "revisar" ? tramite.estado.linea : "";

  const frases = ((t && t.evidencias) || []).map((e, j) => `<button type="button" class="frase" data-boton="clasificacion-${j}" ${al("click", "seleccionar", id, `clasificacion-${j}`)} title="${esc(e.cita)}">
      ${icono("comillas")}<span class="frase__texto">${esc(e.cita.replace(/\s+/g, " "))}</span><span class="frase__lugar">${e.ubicacion ? esc(["cuerpo", "campos"].includes(e.ubicacion.documento) ? "Correo" : e.ubicacion.nombre) : "Sin ubicar"}</span></button>`).join("");
  const titulo = iaDePrueba(c) ? "Trámite (prueba)" : p.no_corresponde && p.tramite !== "Medicina Laboral" ? "Por qué parece no ser de Medicina Laboral" : "Por qué este trámite y tipo de solicitud";
  const porque = `<section class="tarjeta porque"><div class="tarjeta__cabeza"><h2>${icono("chispa")}${titulo}</h2>${t && t.confianza != null ? `<span class="porciento ${t.confianza < metas(c).caso ? "porciento--bajo" : ""}" title="Según el texto y casos parecidos">${pct(t.confianza)}</span>` : ""}</div>
      ${rz.explicacion ? `<p>${esc(rz.explicacion)}</p>` : ""}
      ${frases ? `<div class="frases">${frases}</div>` : `<div class="aviso aviso--aviso">${icono("alerta")}<span>Sin frase que lo respalde: confirme el trámite.</span></div>`}
      ${duda ? `<div class="aviso aviso--aviso">${icono("alerta")}<span>${esc(limpio(duda))}</span></div>` : ""}</section>`;

  const grupos = { remitente: [], afectado: [], tramite: [] };
  a.campos.forEach((f, i) => { if (f.visible && !["tipo_tramite", "tipo_solicitud"].includes(f.campo)) (grupos[f.grupo] || grupos.tramite).push([f, i]); });
  const tabla = Object.entries(grupos).filter(([, l]) => l.length).map(([g, lista]) => `<div class="grupo"><h2>${icono(g === "tramite" ? "documento" : "persona")}${esc(a.grupos[g])}</h2>
      <div class="celdas">${juntarCeldas(lista).map(([f, i]) => celdaDato(id, f, i)).join("")}</div></div>`).join("");

  const extra = rz.descartes.length + rz.consultas.length ? `<details class="tarjeta plegable"><summary>${[rz.descartes.length ? `${plural(rz.descartes.length, "dato de la IA descartado", "datos de la IA descartados")}` : "", rz.consultas.length ? plural(rz.consultas.length, "consulta") : ""].filter(Boolean).join(" · ")}</summary>
      <ul class="extra">${rz.descartes.map(x => `<li>${icono("cruz")}<span><b>${esc(x.etiqueta)}</b>: ${esc(x.motivo)}</span></li>`).join("")}
        ${rz.consultas.map(x => `<li class="extra--${esc(x.nivel)}">${icono(x.nivel === "ok" ? "check" : "alerta")}<span><b>${esc(x.texto)}</b>: ${esc(minuscula(x.resultado))}</span></li>`).join("")}</ul></details>` : "";

  app.innerHTML = `${avisoAsociados(c)}${resumenCaso(c, datos, botonPaso(id, "decision", esReclasificacion(c) ? "Ver la propuesta" : "Ir a Radicar"))}
    <div class="rejilla rejilla--razon">
      <aside class="evidencia"><div class="tarjeta docs" data-docs="${id}"></div></aside>
      <div class="pila pila--junta">${porque}<section class="tarjeta datos-tarjeta"><p class="nota">% = seguridad del dato</p>${tabla}</section>${extra}</div>
    </div>`;

  const inicial = estado.seleccion[id] || (() => {
    for (const nombre of ["documento_afectado", "nombre_afectado"]) {
      const [f, i] = campoPorNombre(a, nombre);
      if (f && f.cita && f.ubicacion) return `campo-${i}`;
    }
    const i = a.campos.findIndex(f => f.cita && f.ubicacion && !["cuerpo", "campos"].includes(f.ubicacion.documento));
    const j = a.campos.findIndex(f => f.cita);
    return i >= 0 ? `campo-${i}` : j >= 0 ? `campo-${j}` : null;
  })();
  refrescarDocs(id);
  prepararPaginas(id);
  if (inicial) seleccionar(id, inicial, false);
}

const SEGUIR_MS = 600, ESPERA_HOJA_MS = 3000, HOJA_LEIDA_MS = 1200, REPASO_MS = 25000;
const vivo = { id: null, fuente: null, m: null, pintura: 0, reloj: 0, cola: null };

function modeloVivo() {
  return { estado: {}, inicio: null, fin: null, docs: new Map(), pasos: [], hechos: new Set(), avisos: new Set(), actividad: [], enCurso: "",
    ia: { pedidas: 0, recibidas: 0, sinRespuesta: 0, tramites: [] }, propuestas: new Map(), datos: null, vista: null, seguir: true, mostrada: "", mostradaEn: 0, tope: 0 };
}
function abrirVivo(id) {
  if (vivo.id === id) return;
  cerrarVivo();
  vivo.id = id;
  vivo.m = modeloVivo();
  const fuente = vivo.fuente = window.operacion ? window.operacion.fuente(`/api/corridas/${id}/eventos`) : new EventSource(`/api/corridas/${id}/eventos`);
  fuente.onmessage = e => { JSON.parse(e.data).forEach(x => aplicarVivo(vivo.m, x)); pintarVivoPronto(); };
  fuente.addEventListener("estado", e => { vivo.m.estado = JSON.parse(e.data); pintarVivoPronto(); });
  fuente.addEventListener("fin", async () => {
    fuente.close();
    vivo.fuente = null;
    const c = estado.corridas[id] = await api(`/api/corridas/${id}`), correo = mensajeBandeja(c.caso);
    if (correo) Object.assign(correo, { vista: id, en_curso: false });
    refrescarBandeja(true);
    if (vivo.id !== id) return;
    vivo.m.fin = c;
    if (vistaDe(id)) { pintarPasos(id, "recepcion"); pintarVivo(); }
  });
  vivo.reloj = setInterval(() => { if (vivo.m && !vivo.m.fin) { pintarCabezaVivo(); pintarPaginaVivo(); } }, 1000);
}

function eventosGuardados(c) {
  const r = c.resultado, a = r.analisis, t = a.tipo || {}, lectura = [], ia = [{ tipo: "ia_pregunta" }], vistas = new Set();
  for (const [documento, d] of Object.entries(r.documentos)) {
    if (documento === "campos") continue;
    const dentro = Object.keys(r.documentos).some(x => x.startsWith(documento + ":"));
    if (documento !== "cuerpo") lectura.push({ tipo: "anexo", documento, nombre: d.nombre, paginas: d.paginas.length || (dentro ? 0 : null) });
    for (const p of d.paginas) {
      const base = { documento, nombre: d.nombre, pagina: p.numero };
      if (p.es_imagen) lectura.push({ tipo: "leyendo", ...base });
      lectura.push({ tipo: "pagina", ...base, texto: textoPagina(p), calidad: p.calidad, como_imagen: p.es_imagen });
    }
  }
  const campos = a.campos.filter(f => f.valor);
  for (const { ubicacion: u } of [...(t.evidencias || []), ...campos]) {
    if (!u || vistas.has(`${u.documento}|${u.pagina}`)) continue;
    vistas.add(`${u.documento}|${u.pagina}`);
    ia.push({ tipo: "ia_lee", documento: u.documento, nombre: (r.documentos[u.documento] || {}).nombre || "", pagina: u.pagina });
  }
  ia.push({ tipo: "ia_respuesta", valida: true, pedido: "clasificacion", tipo_nombre: t.nombre, subtipo_nombre: t.subtipo, tramite: propuestaIA(r.presentacion || {}), datos: [] });
  const datos = { tipo: "datos", campos: campos.map(f => ({ etiqueta: f.etiqueta, valor: f.valor_mostrar, confianza: f.confianza, documento: f.ubicacion && (f.ubicacion.documento === "cuerpo" ? "Mensaje del correo" : nombreCorto(f.ubicacion.nombre || "")), pagina: f.ubicacion && f.ubicacion.pagina })) };
  const lista = [], poner = { lectura_completa: lectura, sugerencia: ia, validacion: [datos] };
  for (const p of c.pasos) {
    lista.push(...(poner[p.clave] || []));
    delete poner[p.clave];
    if (!p.clave.startsWith("lectura_") || p.clave === "lectura_completa") lista.push({ ...p, tipo: "paso", momento: null });
  }
  return lista;
}
function repasar(id) {
  cerrarVivo();
  Object.assign(vivo, { id, m: modeloVivo(), cola: eventosGuardados(estado.corridas[id]) });
  vivo.reloj = setInterval(() => avanzarRepaso(1), Math.max(40, Math.min(700, REPASO_MS / vivo.cola.length)));
  app.innerHTML = "";
  vistaEnVivo(estado.corridas[id]);
  window.scrollTo(0, 0);
}
function avanzarRepaso(cuantos) {
  vivo.cola.splice(0, cuantos).forEach(e => aplicarVivo(vivo.m, e));
  if (!vivo.cola.length) { clearInterval(vivo.reloj); vivo.m.fin = estado.corridas[vivo.id]; }
  pintarVivoPronto();
}
function cerrarRepaso() { const id = vivo.id; cerrarVivo(); vistaRecepcion(estado.corridas[id]); }
function cerrarVivo() {
  if (vivo.fuente) vivo.fuente.close();
  clearInterval(vivo.reloj);
  clearTimeout(vivo.pintura);
  Object.assign(vivo, { id: null, fuente: null, m: null, pintura: 0, cola: null });
}

function docVivo(m, e) {
  if (!m.docs.has(e.documento)) m.docs.set(e.documento, { id: e.documento, nombre: e.nombre, total: 0, paginas: new Map(), leyendo: new Set() });
  return m.docs.get(e.documento);
}
function anotarVivo(m, e, icono, texto, nivel = "") {
  m.actividad.push({ momento: e.momento, icono, texto, nivel });
}
const nombreCorto = nombre => nombre === "Cuerpo de la solicitud" ? "Mensaje del correo" : nombre.split(" > ").pop();
const nombrePagina = e => `${nombreCorto(e.nombre)}${e.pagina ? `, página ${e.pagina}` : ""}`;

const APLICAR = {
  inicio(m, e) { if (m.inicio) Object.assign(m, modeloVivo(), { estado: m.estado }); m.inicio = e.momento; },
  anexo(m, e) { const d = docVivo(m, e); if (e.paginas) d.total = e.paginas; d.contenedor = e.paginas === 0; m.enCurso = `Abriendo ${nombreCorto(e.nombre)}`; },
  leyendo(m, e) {
    docVivo(m, e).leyendo.add(e.pagina || 1);
    m.enCurso = `Leyendo la imagen de ${nombrePagina(e)}`;
  },
  pagina(m, e) {
    const d = docVivo(m, e), n = e.pagina || 1, previa = d.paginas.get(n);
    d.leyendo.delete(n);
    d.paginas.set(n, previa ? { ...previa, texto: [previa.texto, e.texto].filter(x => x.trim()).join("\n\n"), imagen: previa.imagen || e.como_imagen } : { texto: e.texto, calidad: e.calidad, imagen: e.como_imagen });
    if (m.seguir) m.vista = { doc: e.documento, pagina: n, ia: false };
    anotarVivo(m, e, "documento", `${e.documento === "cuerpo" ? "Leído" : e.como_imagen ? "Escaneada" : "Leída"}: ${nombrePagina(e)}${e.calidad == null ? "" : ` · lectura ${pct(e.calidad)}`}`);
  },
  ia_pregunta(m) { m.ia.pedidas++; m.enCurso = "La IA está leyendo la solicitud"; },
  ia_lee(m, e) {
    if (m.seguir && m.docs.has(e.documento)) m.vista = { doc: e.documento, pagina: e.pagina || 1, ia: true };
    m.enCurso = `La IA revisa ${m.docs.has(e.documento) ? nombrePagina(e) : "el mensaje del correo"}`;
    anotarVivo(m, e, "chispa", m.enCurso);
  },
  ia_busca(m, e) {
    m.enCurso = `La IA busca «${e.texto}»`;
    anotarVivo(m, e, "lupa", `${m.enCurso}: ${e.hallados ? plural(e.hallados, "coincidencia") : "sin coincidencias"}`);
  },
  ia_reintento(m, e) { anotarVivo(m, e, "reloj", "La IA tardó: se reintenta", "aviso"); },
  ia_respuesta(m, e) {
    m.ia.recibidas++;
    if (!e.valida) { m.ia.sinRespuesta++; return; }
    const tramite = e.tramite || [e.tipo_nombre, e.subtipo_nombre].filter(Boolean).join(" · ");
    if (tramite) m.ia.tramites.push(tramite);
    for (const d of e.datos) {
      const p = m.propuestas.get(d.campo) || { etiqueta: d.etiqueta, valores: new Map(), documento: d.documento, pagina: d.pagina };
      p.valores.set(d.valor, (p.valores.get(d.valor) || 0) + 1);
      m.propuestas.set(d.campo, p);
    }
    anotarVivo(m, e, "chispa", e.pedido === "clasificacion" ? `La IA propone: ${m.ia.tramites.at(-1) || "sin definir"}` : `La IA encontró ${plural(e.datos.length, "dato")}, cada uno con su frase`);
  },
  consulta(m, e) { m.enCurso = e.titulo; anotarVivo(m, e, "base", e.titulo); },
  datos(m, e) { m.datos = e.campos; m.enCurso = "Comprobando cada dato contra los documentos"; },
  paso(m, e) {
    m.hechos.add(e.clave);
    (e.anexos || []).forEach(a => m.avisos.add(a));
    anotarVivo(m, e, e.nivel === "ok" || e.nivel === "discreto" ? "check" : "alerta", [e.titulo, e.detalle].filter(Boolean).join(": "), e.nivel === "ok" || e.nivel === "discreto" ? "" : "aviso");
  },
};
function aplicarVivo(m, e) { if (APLICAR[e.tipo]) APLICAR[e.tipo](m, e); }

function vistaEnVivo(c) {
  abrirVivo(c.id);
  if (document.getElementById("vivo-cabeza")) { pintarVivo(); return; }
  app.innerHTML = `<section class="tarjeta vivo__cabeza" id="vivo-cabeza" aria-live="polite"></section>
    <div class="vivo">
      <div class="pila">${tarjetaEnLectura(mensajeBandeja(c.caso))}
        <section class="tarjeta"><div class="tarjeta__cabeza"><h2>${icono("clip")}Anexos</h2><span class="tarjeta__nota" id="vivo-total"></span></div><div id="vivo-docs" class="vivo__docs"></div></section>
        <section class="tarjeta"><div class="tarjeta__cabeza"><h2>${icono("reloj")}Avance</h2></div><ol id="vivo-actividad" class="vivo__actividad"></ol></section></div>
      <div class="pila"><section class="tarjeta" id="vivo-pagina"></section><section class="tarjeta" id="vivo-datos" hidden></section></div>
    </div>`;
  vivo.m.mostrada = "";
  pintarVivo();
}
function pintarVivoPronto() {
  if (vivo.pintura) return;
  vivo.pintura = setTimeout(() => { vivo.pintura = 0; pintarVivo(); }, 80);
}
function pintarVivo() {
  if (!vivo.m || !document.getElementById("vivo-cabeza")) return;
  pintarCabezaVivo();
  pintarDocsVivo();
  pintarActividadVivo();
  pintarPaginaVivo();
  pintarDatosVivo();
}

function cuentaVivo(m) {
  const docs = [...m.docs.values()].filter(d => d.id !== "cuerpo"), leidas = docs.reduce((n, d) => n + d.paginas.size, 0);
  return { leidas, total: Math.max(leidas, docs.reduce((n, d) => n + Math.max(d.total, d.paginas.size), 0)) };
}
function faseVivo(m) {
  if (m.fin) return m.fin.estado === "terminada" ? 4 : -1;
  if (m.estado.etapa === "espera" && !m.inicio) return 0;
  if (m.hechos.has("sugerencia")) return 3;
  if (m.hechos.has("lectura_completa")) return 2;
  return 1;
}
function avanceVivo(m) {
  const fase = faseVivo(m);
  if (fase === 4) return 1;
  let v = 0;
  if (fase === 1) {
    const anexos = new Map(), correo = mensajeBandeja((estado.corridas[vivo.id] || {}).caso);
    for (const d of m.docs.values()) {
      if (d.id === "cuerpo") continue;
      const raiz = d.id.split(":")[0], [leidas, total] = anexos.get(raiz) || [0, 0];
      anexos.set(raiz, [leidas + d.paginas.size, total + Math.max(d.total, d.paginas.size)]);
    }
    const n = Math.max(anexos.size, ((correo && correo.adjuntos) || []).length);
    v = n ? .7 * [...anexos.values()].reduce((s, [leidas, total]) => s + (total ? leidas / total : 0), 0) / n : 0;
  } else if (fase === 2) v = .7 + (m.ia.pedidas ? .25 * m.ia.recibidas / m.ia.pedidas : 0);
  else if (fase === 3) v = .95;
  return m.tope = Math.max(m.tope, v);
}
function pintarCabezaVivo() {
  const caja = document.getElementById("vivo-cabeza"), m = vivo.m;
  if (!caja || !m) return;
  const fase = faseVivo(m), { leidas, total } = cuentaVivo(m), hasta = m.fin ? null : Date.now() / 1000;
  const segundos = m.fin ? Math.round(m.fin.duracion_s || 0) : m.inicio ? Math.max(0, Math.round(hasta - m.inicio)) : 0;
  const tiempo = segundos < 60 ? `${segundos} s` : `${Math.floor(segundos / 60)} min ${segundos % 60} s`;
  const antes = m.estado.antes || 0;
  const parte = avanceVivo(m);
  const [titulo, detalle] = {
    "-1": ["El proceso se detuvo por un error", "Puede volver a intentarlo."],
    0: ["En turno", antes ? `Hay ${plural(antes, "solicitud", "solicitudes")} antes` : "Empieza apenas se libere un lugar"],
    1: ["Leyendo el correo y sus anexos", total ? `${leidas} de ${plural(total, "página")}` : "Revisando los archivos"],
    2: ["La IA analiza la solicitud", ""],
    3: ["Comprobando los datos", ""],
    4: ["Listo", plural(total, "página leída", "páginas leídas")],
  }[fase];
  const fases = ["Lectura", "Análisis con IA", "Comprobación"].map((n, i) => `<span class="vivo__fase ${fase > i + 1 ? "vivo__fase--hecha" : fase === i + 1 ? "vivo__fase--actual" : ""}">${fase > i + 1 ? icono("check") : `<b>${i + 1}</b>`}${n}</span>`).join("");
  const boton = fase === 4 ? `<button class="boton boton--primario" ${al("click", "ir", `#/caso/${vivo.id}/analisis`)}>Ver los datos ${icono("flecha")}</button>${vivo.cola ? `<button class="boton boton--secundario" ${al("click", "cerrarRepaso")}>Volver a la lectura</button>` : ""}`
    : vivo.cola ? `<button class="boton boton--secundario" ${al("click", "avanzarRepaso", 1e9)}>Ir al final</button>`
    : fase === -1 ? `<button class="boton boton--primario" ${al("click", "procesar", m.fin.caso, ESTE, vivo.id)}>${icono("reloj")}Reintentar</button>` : `<span class="nota">${m.inicio ? tiempo : ""}</span>`;
  const html = `<div class="vivo__linea"><div class="vivo__avance">${anillo(parte, "Avance", "anillo--grande")}<div><div class="vivo__titulo">${titulo}</div><div class="nota">${[vivo.cola ? "Repaso" : "", detalle].filter(Boolean).join(" · ")}</div></div></div><div class="vivo__fases">${fases}</div><div class="vivo__botones">${boton}</div></div>
    ${fase === 4 ? "" : `<div class="vivo__barra" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(parte * 100)}"><span style="width:${(parte * 100).toFixed(1)}%"></span></div>`}
    ${m.fin || !m.enCurso ? "" : `<div class="vivo__ahora"><span class="cargando">${esc(m.enCurso)}</span></div>`}${fase === 4 ? indicadores(m.fin) : ""}`;
  if (caja.dataset.html !== html) { caja.dataset.html = html; caja.innerHTML = html; }
}
function pintarDocsVivo() {
  const caja = document.getElementById("vivo-docs"), m = vivo.m, { leidas, total } = cuentaVivo(m);
  document.getElementById("vivo-total").textContent = total ? `${leidas} de ${plural(total, "página")}` : "";
  const lectura = faseVivo(m) > 1, correo = mensajeBandeja((estado.corridas[vivo.id] || {}).caso);
  const pendientes = ((correo && correo.adjuntos) || []).filter(a => ![...m.docs.values()].some(d => d.nombre === a.nombre));
  const documentos = [...m.docs.values()].filter(d => !d.contenedor), sinAnexos = !pendientes.length && documentos.every(d => d.id === "cuerpo");
  caja.innerHTML = documentos.map(d => {
    const total = Math.max(d.total, d.paginas.size), leyendo = [...d.leyendo].sort((a, b) => a - b);
    const listo = lectura || total > 0 && d.paginas.size >= total && !leyendo.length;
    const calidad = calidadDe([...d.paginas.values()]);
    const texto = d.id === "cuerpo" ? "Texto del mensaje" : listo ? d.paginas.size ? plural(d.paginas.size, "página leída", "páginas leídas") : "Sin texto que leer" : leyendo.length ? `Leyendo pág. ${leyendo.slice(0, 4).join(", ")}${leyendo.length > 4 ? "…" : ""} · ${d.paginas.size} de ${total || "?"}` : `${d.paginas.size} de ${total || "?"}`;
    return `<button type="button" title="${esc(d.nombre)}" class="vivo__doc ${m.vista && m.vista.doc === d.id ? "vivo__doc--activo" : ""}" ${al("click", "fijarVivo", d.id)}>
      <span class="vivo__doc-nombre">${listo ? icono(m.avisos.has(d.id) ? "alerta" : "check") : ""}${esc(nombreCorto(d.nombre))}</span><span class="nota vivo__doc-nota"><span>${esc(texto)}${calidad == null ? "" : ` · lectura ${pct(calidad)}`}</span><b>${pct(listo ? 1 : total ? d.paginas.size / total : 0)}</b></span>
      <span class="vivo__barra vivo__barra--fina"><span style="width:${listo ? 100 : total ? (100 * d.paginas.size / total).toFixed(1) : 0}%"></span></span></button>`;
  }).join("") + (lectura ? "" : pendientes.map(a => `<div class="vivo__doc vivo__doc--espera"><span class="vivo__doc-nombre">${esc(a.nombre)}</span><span class="nota">En espera</span></div>`).join("")) + (sinAnexos ? `<p class="vacio">Sin anexos.</p>` : "");
}
function pintarActividadVivo() {
  const caja = document.getElementById("vivo-actividad"), lista = vivo.m.actividad;
  if (caja.dataset.n === String(lista.length)) return;
  caja.dataset.n = lista.length;
  caja.innerHTML = lista.slice(-60).reverse().map(a => `<li class="${a.nivel ? "vivo__aviso" : ""}">${icono(a.icono)}<span>${esc(a.texto)}</span>${a.momento ? `<time>${new Date(a.momento * 1000).toLocaleTimeString("es-CO", { hour12: false })}</time>` : ""}</li>`).join("");
}
function fijarVivo(doc, pagina = 0) {
  const m = vivo.m, d = m.docs.get(doc);
  if (!d || !d.paginas.size) return;
  m.seguir = false;
  m.vista = { doc, pagina: pagina || Math.max(...d.paginas.keys()), ia: false };
  m.mostradaEn = 0;
  pintarVivo();
}
function seguirVivo() { vivo.m.seguir = true; vivo.m.mostrada = ""; pintarVivo(); }
function moverVivo(salto) {
  const v = vivo.m.vista, lista = [...vivo.m.docs.get(v.doc).paginas.keys()].sort((a, b) => a - b);
  const n = lista[lista.indexOf(v.pagina) + salto];
  if (n) fijarVivo(v.doc, n);
}
function mirarLaQueSeLee(m) {
  if (!m.seguir || m.fin || m.vista && (m.vista.leyendo || Date.now() - m.mostradaEn < HOJA_LEIDA_MS || m.mostradaEn === 0)) return;
  const d = [...m.docs.values()].find(x => x.leyendo.size);
  if (d) m.vista = { doc: d.id, pagina: Math.min(...d.leyendo), leyendo: true };
}
function pintarPaginaVivo() {
  const caja = document.getElementById("vivo-pagina"), m = vivo.m;
  if (!caja) return;
  mirarLaQueSeLee(m);
  const v = m.vista;
  if (!v) { if (!m.mostrada) caja.innerHTML = `<div class="vacio">Aquí aparece cada página leída.</div>`; return; }
  const d = m.docs.get(v.doc), p = d.paginas.get(v.pagina) || (v.leyendo ? { texto: "", imagen: true } : null);
  if (!p) return;
  const mensaje = v.doc === "cuerpo", leyendo = v.leyendo && !d.paginas.has(v.pagina);
  const firma = `${v.doc}|${v.pagina}|${v.ia}|${leyendo}|${m.seguir}|${p.texto.length}|${!!m.fin}|${m.seguir ? "" : d.paginas.size}`;
  if (firma === m.mostrada) return;
  const hoja = caja.querySelector("img"), falta = (hoja && !hoja.complete ? ESPERA_HOJA_MS : SEGUIR_MS) - (Date.now() - m.mostradaEn);
  if (m.seguir && falta > 0) { setTimeout(() => { if (vivo.m === m) pintarVivoPronto(); }, Math.min(falta, 250)); return; }
  m.mostrada = firma;
  m.mostradaEn = Date.now();
  const total = Math.max(d.total, d.paginas.size);
  caja.innerHTML = `<div class="tarjeta__cabeza"><h2>${icono(v.ia && !m.fin ? "chispa" : "documento")}<span class="vivo__hoja" title="${esc(d.nombre)}">${esc(nombreCorto(d.nombre))}</span></h2>
      <div class="vivo__mover" ${mensaje ? "hidden" : ""}><button class="boton boton--secundario boton--chico" aria-label="Página anterior" ${al("click", "moverVivo", -1)}>${icono("atras")}</button><span class="nota">Página ${esc(v.pagina)} de ${total}</span><button class="boton boton--secundario boton--chico" aria-label="Página siguiente" ${al("click", "moverVivo", 1)}>${icono("adelante")}</button>
      ${m.seguir || m.fin ? "" : `<button class="boton boton--primario boton--chico" ${al("click", "seguirVivo")}>Seguir el avance</button>`}</div></div>
    ${d.nombre.includes(" > ") ? `<p class="nota">Dentro de ${esc(d.nombre.split(" > ").slice(0, -1).join(" > "))}</p>` : ""}
    <div class="lector__meta">${v.ia && !m.fin ? `<span class="metodo metodo--ocr">${icono("chispa")}La IA revisa ${mensaje ? "el mensaje" : "esta página"}</span>` : leyendo ? `<span class="metodo metodo--ocr">${icono("lupa")}Leyendo esta página</span>` : p.imagen ? `<span class="metodo metodo--ocr">${icono("lupa")}Escaneada</span>` : `<span class="metodo">${icono("documento")}Texto</span>`}${p.imagen && p.calidad != null ? `<span class="porciento ${p.calidad < .9 ? "porciento--bajo" : ""}">Lectura ${pct(p.calidad)}</span>` : ""}</div>
    <div class="lector__cuerpo ${mensaje ? "lector__cuerpo--solo" : ""}"><div class="escaner ${leyendo ? "escaner--leyendo" : ""}" ${mensaje ? "hidden" : ""}><img ${mensaje ? 'hidden src="data:,"' : img(`/api/corridas/${vivo.id}/pagina?documento=${encodeURIComponent(v.doc)}&numero=${encodeURIComponent(v.pagina)}`)} alt="Página ${esc(v.pagina)} de ${esc(d.nombre)}" ${al("click", "ampliarVivo", ESTE)}><div class="hoja-tabla" hidden>${mensaje || leyendo ? "" : tablaHoja(p.texto)}</div></div>
      <div class="texto-leido texto-leido--lector">${leyendo ? '<span class="cargando">Leyendo el texto de la página</span>' : esc(p.texto) || '<span class="vacio">La página no tiene texto</span>'}</div></div>`;
  const imagen = caja.querySelector(".escaner img");
  imagen.onerror = () => sinImagenVivo(imagen);
}
function ampliarVivo(imagen) {
  const visor = document.getElementById("visor");
  visor.hidden = false;
  document.body.classList.add("con-visor");
  visor.innerHTML = `<div class="visor__caja" role="dialog" aria-modal="true" aria-label="${esc(imagen.alt)}"><div class="visor__vivo"><div class="docs__cabeza"><h2>${esc(imagen.alt)}</h2><button class="boton boton--primario boton--chico docs__cerrar" ${al("click", "cerrarVisor")}>${icono("cruz")}Cerrar</button></div><div class="hoja"></div></div></div>`;
  const hoja = imagen.cloneNode();
  hoja.removeAttribute("data-al-click");
  visor.querySelector(".hoja").append(hoja);
  visor.onclick = e => { if (e.target === visor) cerrarVisor(); };
  visor.querySelector(".docs__cerrar").focus();
}
function tablaHoja(texto) {
  const lineas = (texto || "").split("\n").filter(l => l.trim());
  const rotulada = l => l.split(" | ").every(c => /^[^:|]{1,80}:( |$)/.test(c));
  const tabuladas = lineas.filter(l => l.includes(" | ") && !rotulada(l));
  if (!lineas.some(l => l.includes(" | "))) return "";
  const tabla = filas => {
    let cabeza = filas.length > 1 ? filas[0] : null, cuerpo = cabeza ? filas.slice(1) : filas;
    if (!tabuladas.length) { cabeza = filas[0].map(c => c.slice(0, c.indexOf(":"))); cuerpo = filas.map(f => f.map(c => c.slice(c.indexOf(":") + 1).trim())); }
    return `<table>${cabeza ? `<thead><tr>${cabeza.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead>` : ""}<tbody>${cuerpo.map(f => `<tr>${f.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
  };
  let html = "", bloque = [];
  const cerrar = () => { if (bloque.length) html += tabla(bloque); bloque = []; };
  for (const l of (texto || "").split("\n")) {
    if (!l.trim()) cerrar();
    else if (!l.includes(" | ")) { cerrar(); html += l.startsWith("Hoja: ") ? `<div class="rotulo">${esc(l)}</div>` : `<p>${esc(l)}</p>`; }
    else if (!tabuladas.length || !rotulada(l)) bloque.push(l.split(" | "));
  }
  cerrar();
  return html;
}
function sinImagenVivo(img) {
  const tabla = img.parentElement.querySelector(".hoja-tabla");
  img.hidden = true;
  if (tabla && tabla.innerHTML.trim()) { tabla.hidden = false; img.parentElement.classList.remove("escaner--leyendo"); }
  else img.parentElement.innerHTML = '<div class="escaner__sin">Este formato se lee como texto</div>';
}
function pintarDatosVivo() {
  const caja = document.getElementById("vivo-datos"), m = vivo.m;
  const filas = m.datos ? m.datos.map(d => [d.etiqueta, d.valor, d.documento ? `${d.documento}${d.pagina ? `, pág. ${d.pagina}` : ""}` : "", "check", d.confianza])
    : [...m.propuestas.values()].map(p => {
      const [[valor], ...otros] = [...p.valores].sort((a, b) => b[1] - a[1]);
      return [p.etiqueta, valor, otros.length ? "hay diferencias" : "coincide", "chispa"];
    });
  const tramite = m.ia.tramites.at(-1);
  caja.hidden = !filas.length && !tramite;
  const html = `<div class="tarjeta__cabeza"><h2>${icono(m.datos ? "check" : "chispa")}${m.datos ? "Datos comprobados" : "La IA encontró"}</h2><span class="tarjeta__nota">${plural(filas.length, "dato")}</span></div>
    ${tramite ? `<p class="vivo__tramite">${esc(tramite)}</p>` : ""}<dl class="vivo__datos">${filas.map(([e, v, n, i, seguro]) => `<div><dt>${esc(e)}${seguro == null ? "" : ` <b class="porciento ${seguro < metas().dato ? "porciento--bajo" : ""}">${pct(seguro)}</b>`}</dt><dd>${esc(v)}</dd><span class="nota">${icono(i)}${esc(n || "Deducido de otros datos")}</span></div>`).join("")}</dl>`;
  if (caja.dataset.html !== html) { caja.dataset.html = html; caja.innerHTML = html; }
}

function textoArea(texto, cabeza = "Posiblemente no es de Medicina Laboral") {
  const m = /^No corresponde a Medicina Laboral(?: — (.+))?$/.exec(limpio(texto) || "");
  return m ? [cabeza, m[1] ? minuscula(m[1]) : ""].filter(Boolean).join(" · ") : limpio(texto);
}
function etiquetaArea(texto) {
  const t = textoArea(texto);
  return `<span class="etiqueta etiqueta--neutra etiqueta--area" title="${esc(t)}">${icono("info")}<span class="etiqueta__texto">${esc(t)}</span></span>`;
}
function avisoArea(texto) {
  return `<div class="aviso aviso--neutra aviso-area" role="status">${icono("info")}<span><b>${esc(textoArea(texto))}.</b>
    Usted decide: puede radicarlo eligiendo el tipo de solicitud o cerrarlo sin radicar.</span></div>`;
}
function avisoCierre(r) {
  return `<div class="aviso aviso--neutra aviso-area" role="status">${icono("archivar")}<span><b>Cerrado sin radicar: ${esc(minuscula(textoArea(r.cierre || "No corresponde a Medicina Laboral", "No es de Medicina Laboral")))}.</b>
    Lo confirmó el radicador; no se envió nada al gestor documental.</span></div>`;
}
function etiquetaCierre(texto) {
  const t = `Cerrado sin radicar: ${minuscula(textoArea(texto, "No es de Medicina Laboral"))}`;
  return `<span class="etiqueta etiqueta--neutra etiqueta--area" title="${esc(t)}">${icono("archivar")}<span class="etiqueta__texto">${esc(t)}</span></span>`;
}
// presentacion.tipo_solicitud también trae las opciones para elegir el tipo: el texto propuesto solo si es texto.
function tipoPropuesto(p) { return typeof p.tipo_solicitud === "string" ? p.tipo_solicitud : ""; }
function propuestaIA(p) {
  return p.no_corresponde && p.tramite !== "Medicina Laboral" ? textoArea(p.no_corresponde) : [p.tramite, tipoPropuesto(p)].filter(Boolean).join(" · ");
}
function minuscula(t) { t = limpio(t); return t && !/^\p{Lu}{2}/u.test(t) ? t[0].toLowerCase() + t.slice(1) : t; }

function vistaDecision(c) {
  if (c.resultado && c.resultado.reclasificacion) { vistaPropuesta(c); return; }
  const d = c.resultado && c.resultado.decision;
  if (!d) { app.innerHTML = `<div class="tarjeta">Sin datos para radicar.</div>`; return; }
  const p = c.resultado.presentacion || {};
  const datos = { ...(p.datos || { total: 0, atencion: 0, revisar: [], categorias: [] }), faltan: faltantes(c) };
  const raz = p.razones || { principales: [], resto: [] };
  const auto = d.ruta === "automatica";
  const otras = auto ? [] : [...raz.principales, ...raz.resto].filter(x => !x.area && !/^Faltan? \d+ dato|^\d+ datos? por confirmar$/.test(x.texto)).slice(0, 3);
  const pendiente = [datos.faltan.length ? `falta${datos.faltan.length > 1 ? "n" : ""} ${plural(datos.faltan.length, "dato")}` : "",
    (datos.revisar || []).length ? `${datos.revisar.length} por confirmar` : ""].filter(Boolean).join(" y ");
  const cerrado = !!c.radicacion && c.radicacion.estado === "cerrado";
  const revise = `Revise antes de radicar${pendiente ? `: ${pendiente}` : ""}.`;
  const estadoCaso = auto ? ["ok", "check", "Lista para radicar."] : p.no_corresponde ? ["neutra", "info", revise] : ["aviso", "alerta", revise];
  app.innerHTML = `${avisoAsociados(c)}${c.resultado.analisis ? resumenCaso(c, datos, sinComparar(c) ? "" : botonPaso(c.id, "despues", "Comparar con lo radicado")) : ""}
    ${cerrado ? "" : `<div class="aviso aviso--${estadoCaso[0]} ${p.no_corresponde ? "" : "aviso--grande"}">${icono(estadoCaso[1])}<span><b>${esc(estadoCaso[2])}</b>${otras.map(x => `<br>${esc(limpio(x.texto))}`).join("")}</span></div>`}
    ${panelRadicacion(c, auto, datos)}${panelFormulario(d, c)}${auto ? panelEnvio(d, c) : ""}`;
}

const ENVIO_TRAMITE = new Set(["tipoTramite", "tipoSolicitud", "tipoEvento", "fechaDictamen", "radicadoRelacionado", "constancia", "numeroSiniestro"]);
function grupoEnvio(nombre) {
  if (/Remitente$/.test(nombre)) return "remitente";
  if (/Afectado$/.test(nombre) || ["generoId", "condicionEspecialId", "esLgtb"].includes(nombre)) return "afectado";
  return ENVIO_TRAMITE.has(nombre) ? "tramite" : "radicacion";
}
function filaEnvio(f, area = "") {
  const crudo = /^(null|none)$/i.test(String(f.valor ?? "").trim()) ? "" : String(f.valor ?? "").trim();
  const sig = f.significado && f.significado !== "None" ? String(f.significado).replace(/\s*\(\d+\)$/, "") : "";
  const porDefecto = /^Sin dato/.test(sig);
  let principal, codigo = "";
  if (f.nombre === "descripcion") {
    const texto = crudo.replace(/\[RAD-IA:[^\]]*\]\s*/g, "").trim();
    principal = texto ? `<details class="envio__desc"><summary><span class="envio__desc-corta">${esc(texto)}</span><span class="envio__ver">Ver todo</span></summary><div class="envio__desc-larga">${esc(texto)}</div></details>` : `<span class="vacio">—</span>`;
    return `<div class="envio__fila"><span class="envio__dato">${esc(f.etiqueta)}</span><span class="envio__valor">${principal}</span></div>`;
  }
  if (crudo === "true" || crudo === "false") principal = crudo === "true" ? "Sí" : "No";
  else if (!crudo) principal = `<span class="vacio">—</span>`;
  else if (sig && !porDefecto && sig.toLowerCase() !== crudo.toLowerCase()) { principal = esc(sig); codigo = crudo; }
  else if (sig && !porDefecto) principal = esc(sig);
  else if (f.nombre === "oficina" && area) { principal = esc(area); codigo = crudo; }
  else principal = esc(crudo);
  if (crudo && porDefecto) codigo = "por defecto";
  return `<div class="envio__fila"><span class="envio__dato">${esc(f.etiqueta)}</span>
    <span class="envio__valor">${principal}${codigo ? `<span class="envio__codigo">${/^\d+$/.test(codigo) ? `código ${esc(codigo)}` : esc(codigo)}</span>` : ""}</span></div>`;
}

function panelRadicacion(c, auto, datos) {
  const r = c.radicacion;
  if (!r) return "";
  const cuando = r.momento ? ` ${fecha(r.momento)}.` : "", encendida = estado.llaves.radicar.activa, m = r.correo;
  const boton = (texto, accion, clase = "primario", permiso = "") => permiso && !permite(permiso)
    ? `<button class="boton boton--${clase} boton--chico" disabled title="${esc(SIN_PERMISO)}">${texto}</button>`
    : `<button class="boton boton--${clase} boton--chico" ${accion}>${texto}</button>`;
  const p = c.resultado.presentacion || {}, otraArea = !!p.no_corresponde && p.tramite !== "Medicina Laboral";
  let aviso, botones = "";
  if (r.estado === "cerrado") {
    aviso = ["neutra", "archivar", "Cerrado sin radicar.", ` ${esc(r.cierre || "No corresponde a Medicina Laboral")}. No se envió nada al gestor documental.`];
  } else if (r.estado === "radicado") {
    aviso = ["ok", "check", `Radicado con el número ${esc(r.numero)}.`, `${cuando}${r.anexos_pendientes ? ` Falta subir ${plural(r.anexos_pendientes, "anexo")} al radicado.` : ""}${r.sin_mover ? ` El correo no se movió: ${esc(r.sin_mover)}` : ""}`];
    if (r.anexos_pendientes) botones = encendida ? boton("Subir anexos", al("click", "enviarCaso", "radicar", c.id), "primario", "casos.radicar") : boton("Encender", al("click", "tocarLlave", "radicar"), "secundario", "interruptores");
  } else if (r.estado === "enviando") aviso = ["info", "reloj", "Radicando…", ""];
  else if (r.estado === "por_verificar") {
    aviso = ["alerta", "alerta", "El envío quedó sin respuesta.", ` Pudo quedar radicado: búsquelo en el gestor documental antes de intentarlo de nuevo.${cuando}`];
    botones = boton("Ya lo busqué y no está", al("click", "confirmarLiberar", c.id), "secundario");
  } else {
    const faltan = !auto && datos.faltan.length;
    aviso = r.estado ? ["falta", "alerta", "No se radicó.", ` ${r.motivos.map(esc).join(". ")}`]
      : otraArea && faltan ? ["neutra", "info", "Posiblemente no es de Medicina Laboral.", " Puede cerrarlo sin radicar o, si decide radicarlo, elegir el tipo de solicitud y completar los datos."]
      : faltan ? ["neutra", "pausa", `${datos.faltan.length > 1 ? "Faltan" : "Falta"} ${plural(datos.faltan.length, "dato")} para radicar.`, ""]
      : encendida ? ["aviso", "enviar", "Listo para radicar.", ""] : ["neutra", "pausa", "Radicar está apagado.", ""];
    if (!faltan) botones = encendida ? boton(`${icono("check")}Radicar`, al("click", "confirmarRadicar", c.id), otraArea ? "secundario" : "primario", "casos.radicar") : boton("Encender", al("click", "tocarLlave", "radicar"), "secundario", "interruptores");
    if (!auto) botones = boton(`${icono("archivar")}Cerrar sin radicar`, al("click", "confirmarCierre", c.id), otraArea ? "primario" : "secundario", "casos.cerrar") + botones;
  }
  if (r.estado === "enviando") botones = "";
  else if (m && m.se_puede && m.movido_a) {
    aviso[3] += ` El correo está en «${esc(m.movido_a)}».`;
    if (estado.llaves.mover.activa) botones += boton(`Devolver a «${esc(m.de)}»`, al("click", "enviarCaso", "devolver", c.id), "secundario");
  } else if (m && m.se_puede && m.destino && estado.llaves.mover.activa) botones += boton(`Mover a «${esc(m.destino)}»`, al("click", "enviarCaso", "mover", c.id), "secundario");
  return `<div class="aviso aviso--${aviso[0]} aviso--grande radicacion">${icono(aviso[1])}<span><b>${aviso[2]}</b>${aviso[3]}</span><span class="radicacion__botones">${botones}</span></div>`;
}
function confirmarLiberar(id) {
  preguntar("Permitir radicarlo de nuevo", "Si el caso sí quedó radicado, se crearía un radicado repetido. Confirme que lo buscó y no está.", "No está, permitir", () => enviarCaso("liberar", id));
}
function confirmarRadicar(id) {
  const mueve = estado.llaves.mover.activa && ((estado.corridas[id].radicacion || {}).correo || {}).se_puede;
  const tipo = pideTipo(estado.corridas[id]) ? estado.tipoSolicitud[id] : "";
  preguntar("¿Radicar este correo de verdad?", `Se crea un radicado real${mueve ? ", el correo cambia de carpeta" : ""} y no se puede deshacer. ¿Nadie lo ha radicado ya?`, "Sí, radicar",
    () => enviarCaso("radicar", id, tipo ? `?tipo_solicitud=${encodeURIComponent(tipo)}` : ""));
}
function confirmarCierre(id) {
  const c = estado.corridas[id], ci = ((c.resultado || {}).presentacion || {}).cierre || { opciones: [], sugerida: null };
  const modal = document.getElementById("modal");
  let elegida = ci.sugerida || "";
  modal.innerHTML = `<div class="aviso-modal__caja" role="dialog" aria-modal="true" aria-label="Cerrar sin radicar"><h2>¿Cerrar sin radicar?</h2>
    <p>Confirma que este correo no corresponde a Medicina Laboral. No se envía nada al gestor documental. El caso queda cerrado y ya no se radica.</p>
    <div class="buzon__campo cierre__categoria"><span>Qué es${ci.sugerida ? " (lo que propone la IA)" : ""}</span>${elegir({ clave: "cierre:categoria", valor: elegida,
      mostrar: (ci.opciones.find(([k]) => k === elegida) || [])[1] || "", vacio: "Elija qué es (opcional)", opciones: ci.opciones, alElegir: v => { elegida = v; } })}</div>
    <div class="aviso-modal__botones"><button class="boton boton--secundario" ${al("click", "cerrarModal")}>Cancelar</button>
    <button class="boton boton--primario" id="modal-si">${icono("archivar")}Sí, cerrar sin radicar</button></div></div>`;
  modal.hidden = false;
  modal.onclick = e => { if (e.target === modal) cerrarModal(); };
  const si = document.getElementById("modal-si");
  si.focus();
  si.onclick = () => { cerrarModal(); enviarCaso("cerrar", id, elegida ? `?categoria=${encodeURIComponent(elegida)}` : ""); };
}
async function enviarCaso(accion, id, consulta = "") {
  const c = estado.corridas[id], antes = c.radicacion;
  if (accion === "radicar") { c.radicacion = { ...antes, estado: "enviando" }; pintar(); }
  document.querySelectorAll(".radicacion button").forEach(b => { b.disabled = true; });
  try { c.radicacion = await api(`/api/corridas/${id}/${accion}${consulta}`, { method: "POST" }); } catch (e) {
    try { c.radicacion = (await api(`/api/corridas/${id}`)).radicacion; } catch (x) { c.radicacion = antes; }
    avisar("No se completó", e.message.startsWith("respuesta") ? "Hubo un error. Revise el estado del caso antes de repetirlo." : e.message);
  }
  pintar();
}

function panelEnvio(d, c) {
  if (!d.envio || (c.ediciones && Object.keys(c.ediciones).length)) return "";
  const grupos = [["remitente", "Quien envía"], ["afectado", "Afectado"], ["tramite", "Trámite"], ["radicacion", "Otros"]];
  const filas = g => d.envio.campos.filter(f => grupoEnvio(f.nombre) === g).map(f => filaEnvio(f, d.asignacion && d.asignacion.area)).join("");
  const secciones = grupos.map(([g, titulo]) => { const f = filas(g); return f ? `<div class="envio__grupo"><h3>${titulo}</h3><div class="envio__filas">${f}</div></div>` : ""; }).join("");
  return `<details class="tarjeta lista-tarjeta"><summary>${icono("enviar")}Ver lo que recibe el gestor documental</summary><div class="envio">${secciones}</div></details>`;
}

function editable(c) {
  const r = c.radicacion;
  return !!r && permite("casos.radicar") && !["radicado", "enviando", "por_verificar", "cerrado"].includes(r.estado);
}
function valorDe(c, f) {
  const e = c.ediciones || {};
  return f.campo in e ? { valor: e[f.campo].valor, mostrar: e[f.campo].mostrar, corregido: true } : { valor: f.valor, mostrar: f.valor_mostrar || f.valor, corregido: false };
}
function faltantes(c) {
  const a = c.resultado.analisis, ed = new Set(c.editables || []);
  const tipo = pideTipo(c) && !estado.tipoSolicitud[c.id] ? ["Tipo de solicitud"] : [];
  return [...tipo, ...a.campos.filter(f => f.obligatorio && ed.has(f.campo) && !valorDe(c, f).valor).map(f => f.etiqueta)];
}
function pideTipo(c) {
  const t = ((c.resultado || {}).presentacion || {}).tipo_solicitud;
  return !!(t && t.pedir);
}
function campoTipoSolicitud(c, activo) {
  if (!pideTipo(c)) return "";
  const opciones = c.resultado.presentacion.tipo_solicitud.opciones || [], valor = estado.tipoSolicitud[c.id] || "";
  return `<div class="formulario__seccion"><h3>Tipo de solicitud</h3><div class="campos"><div class="campo">
    <label>Tipo de solicitud de Medicina Laboral<span class="ob">*</span></label>
    <div class="campo__caja ${valor ? "campo__caja--corregido" : "campo__caja--falta"}">${elegir({ clave: `tipo_solicitud:${c.id}`, valor,
      mostrar: (opciones.find(([k]) => k === valor) || [])[1] || "", vacio: "Elija el tipo de solicitud", opciones, deshabilitado: !activo,
      clase: "campo__entrada", alElegir: v => elegirTipoSolicitud(c.id, v) })}</div></div></div></div>`;
}
function elegirTipoSolicitud(id, valor) {
  estado.tipoSolicitud[id] = valor;
  const y = window.scrollY;
  pintar();
  window.scrollTo(0, y);
}
function campoEditable(c, f, i, activo) {
  const v = valorDe(c, f), e = f.estado || {}, lista = LISTAS.has(f.validador_ui);
  const clase = !v.valor && f.obligatorio ? "campo__caja--falta" : v.corregido ? "campo__caja--corregido" : ["revisar", "prellenado"].includes(e.codigo) ? "campo__caja--aviso" : "";
  const origen = !v.corregido && f.respaldo ? botonOrigen(c.id, f, i) : "";
  const nivel = v.corregido ? `<span class="estado estado--ok">${icono("persona")}Corregido</span>`
    : !origen || ["revisar", "prellenado", "falta", "clasificado"].includes(e.codigo) ? chipEstado(e) : "";
  const porc = !v.corregido && v.valor && f.confianza != null ? `<span class="campo__pct">${pct(f.confianza)}</span>` : "";
  const entrada = lista
    ? elegir({ clave: `campo:${f.campo}`, valor: v.valor || "", mostrar: v.mostrar || v.valor || "", deshabilitado: !activo, clase: "campo__entrada",
        memoria: `${c.id}:${f.campo}:${JSON.stringify(c.ediciones || {})}`, alElegir: valor => guardarCampo(c.id, f.campo, valor),
        cargar: () => api(`/api/corridas/${c.id}/opciones?campo=${encodeURIComponent(f.campo)}`).then(r => r.opciones || []) })
    : `<input class="campo__entrada" data-campo="${f.campo}" value="${esc(v.mostrar || "")}" ${activo ? "" : "readonly"}
        ${al("keydown", "soltarConEnter", EVENTO, ESTE)} ${al("change", "guardarCampo", c.id, f.campo, VALOR)}>`;
  const aviso = v.corregido ? "" : traeOtro(f), distintos = v.corregido || lista || !activo ? [] : f.otros_valores || [];
  const otras = (aviso ? `<span class="campo__otro">${esc(aviso)}</span>` : "") + distintos.map(o => `<button class="enlace-btn" ${al("click", "guardarCampo", c.id, f.campo, o)}>${aviso && distintos.length === 1 ? "Usar esta" : `Usar ${esc(o)}`}</button>`).join("");
  const volver = v.corregido && activo ? `<button class="enlace-btn" ${al("click", "guardarCampo", c.id, f.campo, null)}>${icono("atras")}Volver a lo sugerido</button>` : "";
  return `<div class="campo"><label title="${esc(f.etiqueta)}">${esc(etiquetaCorta(f))}${f.obligatorio ? '<span class="ob">*</span>' : ""}</label>
    <div class="campo__caja ${clase}">${entrada}${porc}</div>
    <div class="campo__pie">${nivel}${origen}${volver}${otras}<span class="campo__error" data-error="${f.campo}"></span></div></div>`;
}
function botonOrigen(id, f, i) {
  const [icon, texto] = origenDato(f);
  return `<button class="enlace-btn campo__origen" data-boton="campo-${i}" ${al("click", "verCita", id, i)} title="Ver de dónde sale">${icono(icon)}${esc(texto)} ›</button>`;
}
const LISTAS = new Set(["tipo_documento", "genero", "tipo_remitente", "tipo_evento", "condicion_especial", "si_no", "pais", "departamento", "municipio"]);
async function guardarCampo(id, campo, valor) {
  const c = estado.corridas[id], error = document.querySelector(`[data-error="${campo}"]`);
  try {
    const r = await api(`/api/corridas/${id}/campo`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ campo, valor }) });
    c.ediciones = r.ediciones;
    const y = window.scrollY;
    pintar();
    window.scrollTo(0, y);
    if (r.aviso) { const x = document.querySelector(`[data-error="${campo}"]`); if (x) x.textContent = r.aviso; }
  } catch (e) { if (error) error.textContent = e.message; }
}
function panelFormulario(d, c) {
  const a = c.resultado.analisis, ed = new Set(c.editables || []), activo = editable(c);
  const grupos = { remitente: "Quien envía", afectado: "Afectado", tramite: "Trámite" };
  const indice = new Map(a.campos.map((f, i) => [f.campo, i]));
  const visibles = a.campos.filter(f => ed.has(f.campo));
  const seccion = (g, lista) => lista.length ? `<div class="formulario__seccion"><h3>${grupos[g]}</h3><div class="campos">${lista.map(f => campoEditable(c, f, indice.get(f.campo), activo)).join("")}</div></div>` : "";
  const principales = g => visibles.filter(f => f.grupo === g && (f.obligatorio || valorDe(c, f).valor || (f.estado || {}).codigo === "revisar"));
  const opcionales = visibles.filter(f => !f.obligatorio && !valorDe(c, f).valor && (f.estado || {}).codigo !== "revisar");
  const anexos = (d.formulario || {}).anexos || [];
  return `<div class="formulario aparece">
    <div class="formulario__cabeza"><div><h2>Datos para radicar</h2></div>${activo ? "" : `<small>${!c.radicacion || !permite("casos.radicar") ? "Solo consulta." : c.radicacion.estado === "cerrado" ? "Se cerró sin radicar: los datos no se cambian." : "Ya se envió: los datos no se cambian aquí."}</small>`}</div>
    <div class="formulario__cuerpo">
      ${campoTipoSolicitud(c, activo)}
      ${["remitente", "afectado", "tramite"].map(g => seccion(g, principales(g))).join("")}
      ${opcionales.length && activo ? `<details class="formulario__seccion"><summary>Otros datos (opcionales): ${opcionales.length}</summary><div class="campos">${opcionales.map(f => campoEditable(c, f, indice.get(f.campo), activo)).join("")}</div></details>` : ""}
      ${anexos.length ? `<div class="formulario__seccion"><h3>Anexos</h3><div class="adjuntos">${anexos.map(x => adjuntoAbre(c, x.nombre, x.tipo, detalleAnexo(c, x))).join("")}</div></div>` : ""}
    </div></div>`;
}
function detalleAnexo(c, x) {
  const d = documentosDe(c).find(y => y.anexo && y.nombre === x.nombre);
  const n = d ? d.paginas.length : 0;
  return [n ? pags(n) : "", x.lectura && x.lectura !== "Leído" ? x.lectura : ""].filter(Boolean).join(" · ");
}
function cerrarModal() { const m = document.getElementById("modal"); if (m) m.hidden = true; }

function vistaDespues(c) {
  const r = c.resultado;
  const d = r && r.decision;
  const real = r && r.caso && r.caso.con_verdad;
  const cabeza = real ? "" : `<div class="encabezado"><div><h1>Comparación con lo radicado</h1></div></div>`;
  if (d && d.ruta === "automatica" && !real) {
    app.innerHTML = cabeza + `<div class="cifras">${cifra("enviar", "Ruta", "Radicación automática", "", "ok", true)}</div>
      <div class="aviso aviso--demo">${icono("pausa")}<span>Radicar está apagado: aún no hay radicado para comparar.</span></div>`;
    return;
  }
  app.innerHTML = cabeza + `<div id="despues"><div class="tarjeta"><span class="cargando">Comparando…</span></div></div>`;
  if (c.despues) pintarDespues(c, c.despues); else cargarDespues(c.id);
}

async function cargarDespues(id) {
  if (estado.cargandoDespues[id]) return;
  estado.cargandoDespues[id] = true;
  try {
    const r = await api(`/api/corridas/${id}/despues`, { method: "POST" });
    estado.corridas[id].despues = r;
    if (location.hash.includes(`${id}/despues`)) pintarDespues(estado.corridas[id], r);
  } catch (e) {
    const caja = document.getElementById("despues");
    if (caja) caja.innerHTML = `<div class="aviso aviso--alerta">${icono("alerta")}<span>No se pudo hacer la comparación. <button class="enlace-btn" ${al("click", "cargarDespues", id)}>Reintentar</button></span></div>`;
  } finally { estado.cargandoDespues[id] = false; }
}

function volverBandeja() {
  return `<div class="siguiente"><button class="boton boton--primario" ${al("click", "ir", "#/")}>${icono("bandeja")}Volver a la bandeja</button></div>`;
}
function dona(valor, texto) {
  const radio = 52, largo = 2 * Math.PI * radio;
  const v = valor == null ? 0 : Math.max(0, Math.min(100, valor));
  return `<svg class="dona" viewBox="0 0 130 130" role="img" aria-label="${esc(texto)}">
    <circle class="dona__fondo" cx="65" cy="65" r="${radio}"/>
    <circle class="dona__valor" cx="65" cy="65" r="${radio}" stroke-dasharray="${largo.toFixed(1)}" stroke-dashoffset="${(largo * (1 - v / 100)).toFixed(1)}"/>
    <text x="65" y="63" text-anchor="middle" font-size="26" font-weight="600">${valor == null ? "—" : valor + " %"}</text>
    <text x="65" y="84" text-anchor="middle" font-size="11" fill="#5D6977">coinciden</text></svg>`;
}
function cambioHtml(x, simulado = false) {
  const antes = x.sugerido == null ? '<span class="vacio">Sin valor</span>' : `<span class="cambio__antes">${esc(x.sugerido)}</span>`;
  const despues = x.final == null ? '<span class="vacio">Sin valor</span>' : `<span class="cambio__despues">${esc(x.final)}</span>`;
  return `<div class="cambio cambio--${esc(x.estado || (x.coincide ? "coincide" : "difiere"))}"><span class="cambio__nombre">${esc(x.etiqueta)}</span>
    <span class="cambio__valores">${x.estado === "falto" ? `<span class="nota">${simulado ? "Final" : "Radicado"}:</span>${despues}` : `${antes}<span class="cambio__flecha">${icono("flecha")}</span>${despues}`}</span></div>`;
}
function aciertosHtml(lista) {
  return `<div class="aciertos">${lista.map(x => `<div class="acierto">${icono("check")}<div><div class="acierto__nombre">${esc(x.etiqueta)}</div><div class="acierto__valor">${esc(x.final ?? x.sugerido ?? "")}</div></div></div>`).join("")}</div>`;
}

function pintarDespues(c, r) {
  const caja = document.getElementById("despues");
  if (!caja) return;
  if (r.modo === "real") { caja.innerHTML = despuesReal(c, r); return; }
  if (!r.aplica) { caja.innerHTML = `<div class="aviso aviso--info">${icono("info")}<span>Este caso no pasó por el formulario.</span></div>`; return; }
  caja.innerHTML = despuesSimulado(c, r);
}

function despuesReal(c, r) {
  const k = r.cuenta;
  const comparados = k.coincide + k.difiere;
  const categorias = [
    { nivel: "ok", rotulo: "Coinciden", cantidad: k.coincide }, { nivel: "aviso", rotulo: "Distintos", cantidad: k.difiere },
    { nivel: "falta", rotulo: "Agregados por la Persona", cantidad: k.falto }, { nivel: "neutra", rotulo: "Sin comparar", cantidad: k.sobra + k.no_comparable },
  ].filter(x => x.cantidad);
  const por = e => r.campos.filter(x => x.estado === e);
  const titulo = comparados ? `${k.coincide} de ${comparados} iguales` : "No hubo datos que comparar";
  const texto = [plural(k.difiere, "distinto", "distintos"), k.falto ? `${k.falto} ${k.falto === 1 ? "agregado" : "agregados"} por la Persona` : ""].filter(Boolean).join(" · ");
  const otros = [...por("sobra").map(x => ({ ...x, nota: "Vacío al radicar" })), ...por("no_comparable").map(x => ({ ...x, nota: "No se pudo comparar" }))];
  return `<div class="pila">
    <section class="tarjeta aparece"><div class="marcador">${dona(r.acierto, titulo)}
      <div><div class="marcador__titulo">${esc(titulo)}</div><p class="marcador__texto">${esc(texto)}</p>
        <div style="margin-top:.875rem">${barraCategorias(categorias)}</div></div></div></section>
    ${k.difiere ? `<section class="tarjeta lista-tarjeta aparece"><div class="tarjeta__cabeza"><h2>${icono("persona")}Se radicó distinto</h2><span class="tarjeta__nota">propuesto → radicado</span></div>
      <div class="comparacion">${por("difiere").map(x => cambioHtml(x)).join("")}</div></section>` : ""}
    ${k.falto ? `<section class="tarjeta lista-tarjeta aparece"><div class="tarjeta__cabeza"><h2>${icono("cruz")}Lo agregó la Persona</h2></div>
      <div class="comparacion">${por("falto").map(x => cambioHtml(x)).join("")}</div></section>` : ""}
    ${k.coincide ? `<section class="tarjeta aparece"><div class="tarjeta__cabeza"><h2>${icono("check")}Iguales a lo radicado</h2><span class="tarjeta__nota">${plural(k.coincide, "dato")}</span></div>${aciertosHtml(por("coincide"))}</section>` : ""}
    ${otros.length ? `<div class="tarjeta"><details class="plegable"><summary>${plural(otros.length, "dato sin comparar", "datos sin comparar")}</summary>
      <div class="comparacion" style="margin-top:.625rem">${otros.map(x => `<div class="cambio"><span class="cambio__nombre">${esc(x.etiqueta)}</span><span class="cambio__valores">${esc(x.sugerido ?? x.final ?? "")} <span class="nota">· ${esc(x.nota)}</span></span></div>`).join("")}</div></details></div>` : ""}
    ${volverBandeja()}
  </div>`;
}

function despuesSimulado(c, r) {
  const corregidos = r.campos.filter(x => !x.coincide);
  const aciertos = r.campos.filter(x => x.coincide);
  const titulo = `${aciertos.length} de ${r.campos.length} datos sugeridos se confirmaron`;
  return `<div class="pila">
    <div class="aviso aviso--demo">${icono("info")}<span>Ejemplo: simula que una Persona revisa y radica.</span></div>
    <section class="tarjeta aparece"><div class="marcador">${dona(r.acierto, titulo)}
      <div><div class="marcador__titulo">${esc(titulo)}</div>
        <p class="marcador__texto">Radicado ${esc(r.numero)}</p></div></div></section>
    ${corregidos.length ? `<section class="tarjeta lista-tarjeta aparece"><div class="tarjeta__cabeza"><h2>${icono("persona")}Lo que corrigió la Persona</h2><span class="tarjeta__nota">sugerido → final</span></div>
      <div class="comparacion">${corregidos.map(x => cambioHtml(x, true)).join("")}</div></section>` : ""}
    ${aciertos.length ? `<section class="tarjeta aparece"><div class="tarjeta__cabeza"><h2>${icono("check")}Confirmados por la Persona</h2><span class="tarjeta__nota">${plural(aciertos.length, "dato")}</span></div>${aciertosHtml(aciertos)}</section>` : ""}
    ${volverBandeja()}
  </div>`;
}

if (!window.operacion) iniciar();

const ELEGIR = new Map(), OPCIONES_GUARDADAS = new Map();
let elegirAbierto = null;
function elegir({ clave, valor = "", mostrar = "", vacio = "Elegir…", opciones = null, cargar = null, memoria = "", alElegir, deshabilitado = false, clase = "" }) {
  ELEGIR.set(clave, { valor, mostrar, opciones, cargar, memoria, alElegir });
  return `<button type="button" class="elegir ${clase} ${valor ? "" : "elegir--vacio"}" data-elegir="${esc(clave)}" aria-haspopup="listbox" aria-expanded="false"
    ${deshabilitado ? "disabled" : ""} ${al("click", "elegirAbrir", ESTE)} ${al("keydown", "elegirTecla", EVENTO)}><span class="elegir__texto">${esc(valor ? mostrar || valor : vacio)}</span>${icono("abajo", "i elegir__flecha")}</button>`;
}
async function elegirAbrir(boton) {
  const abierto = elegirAbierto && elegirAbierto.boton === boton;
  elegirCerrar();
  const d = ELEGIR.get(boton.dataset.elegir);
  if (abierto || !d || boton.disabled) return;
  const panel = document.createElement("div");
  panel.className = "elegir-panel";
  panel.setAttribute("role", "listbox");
  panel.innerHTML = `<div class="elegir-panel__nota"><span class="cargando">Cargando opciones…</span></div>`;
  document.body.appendChild(panel);
  const a = elegirAbierto = { boton, clave: boton.dataset.elegir, d, panel, opciones: [], filtradas: [], activo: 0, filtro: "" };
  boton.setAttribute("aria-expanded", "true");
  boton.classList.add("elegir--abierto");
  elegirUbicar();
  let opciones = d.opciones || (d.memoria && OPCIONES_GUARDADAS.get(d.memoria));
  if (!opciones) {
    try { opciones = await d.cargar(); if (d.memoria) OPCIONES_GUARDADAS.set(d.memoria, opciones); }
    catch (e) { if (elegirAbierto === a) { panel.innerHTML = `<div class="elegir-panel__nota">No se pudieron cargar las opciones.</div>`; elegirUbicar(); } return; }
  }
  if (elegirAbierto !== a) return;
  a.opciones = opciones;
  a.activo = Math.max(0, opciones.findIndex(([v]) => v === d.valor));
  elegirPintar(true);
}
function elegirPintar(enfocar) {
  const a = elegirAbierto;
  if (!a) return;
  if (!a.panel.querySelector(".elegir-panel__lista")) {
    a.panel.innerHTML = `${a.opciones.length > 7 ? `<div class="elegir-panel__buscar">${icono("lupa")}<input type="text" placeholder="Buscar…" aria-label="Buscar"
      ${al("input", "elegirFiltrar", VALOR)} ${al("keydown", "elegirTecla", EVENTO)}></div>` : ""}<div class="elegir-panel__lista"></div>`;
  }
  const f = sinTildes(a.filtro);
  a.filtradas = a.opciones.filter(([, t]) => !f || sinTildes(t).includes(f));
  a.activo = Math.min(a.activo, Math.max(0, a.filtradas.length - 1));
  a.panel.querySelector(".elegir-panel__lista").innerHTML = a.filtradas.length
    ? a.filtradas.map(([v, t], k) => `<div class="elegir-panel__op ${k === a.activo ? "elegir-panel__op--activa" : ""} ${v === a.d.valor ? "elegir-panel__op--elegida" : ""}"
        role="option" aria-selected="${v === a.d.valor}" data-k="${k}" ${al("mousedown", "tomarOpcion", EVENTO, k)} ${al("mousemove", "elegirMarcar", k)}>
        <span>${esc(t)}</span>${v === a.d.valor ? icono("check", "i elegir-panel__marca") : ""}</div>`).join("")
    : `<div class="elegir-panel__nota">Sin resultados</div>`;
  elegirUbicar();
  if (enfocar) (a.panel.querySelector("input") || a.boton).focus();
  elegirVer();
}
function elegirVer() {
  const op = elegirAbierto && elegirAbierto.panel.querySelector(".elegir-panel__op--activa");
  if (op) op.scrollIntoView({ block: "nearest" });
}
function elegirMarcar(k) {
  const a = elegirAbierto;
  if (!a || a.activo === k) return;
  a.activo = k;
  a.panel.querySelectorAll(".elegir-panel__op").forEach(x => x.classList.toggle("elegir-panel__op--activa", +x.dataset.k === k));
}
function elegirFiltrar(texto) {
  if (!elegirAbierto) return;
  elegirAbierto.filtro = texto;
  elegirAbierto.activo = 0;
  elegirPintar(false);
}
function tomarOpcion(e, k) { e.preventDefault(); elegirTomar(k); }
function elegirTomar(k) {
  const a = elegirAbierto;
  if (!a || !a.filtradas[k]) return;
  const [valor, texto] = a.filtradas[k], boton = a.boton;
  elegirCerrar();
  boton.focus();
  if (valor === a.d.valor) return;
  boton.querySelector(".elegir__texto").textContent = texto;
  boton.classList.remove("elegir--vacio");
  a.d.alElegir(valor);
}
function elegirTecla(e) {
  const a = elegirAbierto, sobreBoton = e.target.classList.contains("elegir");
  if (!a || (sobreBoton && a.boton !== e.target)) {
    if (sobreBoton && ["ArrowDown", "ArrowUp", "Enter", " "].includes(e.key)) { e.preventDefault(); elegirAbrir(e.target); }
    return;
  }
  const mover = n => { e.preventDefault(); elegirMarcar(Math.min(Math.max(a.activo + n, 0), a.filtradas.length - 1)); elegirVer(); };
  if (e.key === "ArrowDown") mover(1);
  else if (e.key === "ArrowUp") mover(-1);
  else if (e.key === "PageDown") mover(8);
  else if (e.key === "PageUp") mover(-8);
  else if (e.key === "Enter" || (e.key === " " && sobreBoton)) { e.preventDefault(); elegirTomar(a.activo); }
  else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); const b = a.boton; elegirCerrar(); b.focus(); }
  else if (e.key === "Tab") elegirCerrar();
}
function elegirCerrar() {
  const a = elegirAbierto;
  if (!a) return;
  elegirAbierto = null;
  a.panel.remove();
  document.querySelectorAll(".elegir--abierto").forEach(b => { b.classList.remove("elegir--abierto"); b.setAttribute("aria-expanded", "false"); });
}
function elegirUbicar() {
  const a = elegirAbierto;
  if (!a) return;
  if (!a.boton.isConnected) {
    const nuevo = document.querySelector(`[data-elegir="${CSS.escape(a.clave)}"]`);
    if (!nuevo || nuevo.disabled) return elegirCerrar();
    a.boton = nuevo;
    nuevo.classList.add("elegir--abierto");
    nuevo.setAttribute("aria-expanded", "true");
  }
  const r = (a.boton.closest(".campo__caja") || a.boton).getBoundingClientRect(), alto = window.innerHeight, ancho = window.innerWidth, margen = 8, separacion = 6;
  if (r.bottom < 0 || r.top > alto) return elegirCerrar();
  a.panel.style.maxHeight = "";
  const natural = Math.min(a.panel.scrollHeight, 340);
  const abajo = alto - r.bottom - margen - separacion, arriba = r.top - margen - separacion;
  const haciaArriba = abajo < natural && arriba > abajo;
  const ancho_panel = Math.min(Math.max(r.width, 240), ancho - 2 * margen);
  Object.assign(a.panel.style, {
    left: `${Math.min(Math.max(margen, r.left), ancho - ancho_panel - margen)}px`, width: `${ancho_panel}px`,
    maxHeight: `${Math.max(120, Math.min(340, haciaArriba ? arriba : abajo))}px`,
    top: haciaArriba ? "auto" : `${r.bottom + separacion}px`, bottom: haciaArriba ? `${alto - r.top + separacion}px` : "auto",
  });
  a.panel.classList.toggle("elegir-panel--arriba", haciaArriba);
}
document.addEventListener("mousedown", e => {
  if (elegirAbierto && !elegirAbierto.panel.contains(e.target) && !elegirAbierto.boton.contains(e.target)) elegirCerrar();
}, true);
window.addEventListener("scroll", e => { if (elegirAbierto && !elegirAbierto.panel.contains(e.target)) elegirUbicar(); }, true);
window.addEventListener("resize", () => elegirUbicar());
new MutationObserver(() => { if (elegirAbierto && !elegirAbierto.boton.isConnected) elegirUbicar(); }).observe(document.body, { childList: true, subtree: true });

const ACCIONES = {
  click: { abrirAjustes, abrirCuerpo, abrirVisor, accionBuzon, alternarGuardados, ampliarVivo, avanzarRepaso, cargarDespues, cerrarModal, cerrarRepaso, cerrarVisor, confirmarCierre,
    confirmarLiberar, confirmarRadicar, copiar, docsAbrir, docsAlDato, docsIrHallado, docsLupa, docsModo, docsPagina, docsQuitar, docsVolver, docsZoom, elegirAbrir,
    enviarCaso, fijarVivo, guardarAjustes, guardarCampo, iniciar, ir, irADato, irSinTerminar, masBuzon, mostrarPaginaLector, moverAjuste, moverVivo, procesar, quitarBuzon,
    reintentarConsulta, reintentarLista, repasar, seguirVivo, seleccionar, tocarLlave, verBandeja, verCita, verProcesados },
  input: { buscarBuzon, docsBuscar, elegirFiltrar },
  change: { guardarCampo },
  keydown: { elegirTecla, soltarConEnter },
  mousedown: { tomarOpcion },
  mousemove: { elegirMarcar },
};
for (const [tipo, acciones] of Object.entries(ACCIONES)) {
  document.addEventListener(tipo, e => {
    const el = e.target instanceof Element && e.target.closest(`[data-al-${tipo}]`);
    if (!el || el.matches(":disabled")) return;
    const [accion, ...datos] = JSON.parse(el.getAttribute(`data-al-${tipo}`));
    if (Object.hasOwn(acciones, accion)) acciones[accion](...datos.map(d => d === null || typeof d !== "object" ? d : { este: el, valor: el.value, evento: e }[d.$]));
  });
}
