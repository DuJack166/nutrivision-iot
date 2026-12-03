/**
 * app.js - Orquestador de la interfaz web de NutriVision.
 *
 * Responsabilidades:
 *   - Consultar /api/estado cada segundo y repartir los datos al gemelo 3D,
 *     a las gráficas y a los paneles.
 *   - TIEMPO REAL: conectarse al broker MQTT (el mismo del ESP32) y pintar
 *     la telemetría de Wokwi apenas llega (~0,2 s), sin esperar al servidor.
 *     Los comandos remotos también se publican directo al ESP32 por MQTT.
 *   - Mostrar el estado del bot de Telegram y enviar reportes manuales.
 *   - Cambiar de modo (Wokwi / Laboratorio).
 *   - Colocar frutas del dataset, subir fotos o capturar con la cámara web.
 *   - Enviar comandos remotos al ESP32.
 */

import { iniciarGemelo, actualizarGemelo, colocarFruta, animarComando } from "./gemelo3d.js";
import { crearGraficas, actualizarGraficas, agregarPuntoEnVivo } from "./graficas.js";

const INTERVALO_CONSULTA_MS = 1000;
// Si llegó telemetría MQTT hace menos de 2 s, la consulta al servidor no
// pisa las lecturas (el dato MQTT es más reciente).
const VIGENCIA_TELEMETRIA_MQTT_MS = 2000;

// Buzzer: UN solo pulso corto por evento, con la misma frecuencia y duración
// que el firmware del ESP32. Ningún sonido pasa de 0,25 s.
const SONIDOS_BUZZER = {
  FRESCA:      { frecuenciaHz: 1200, duracionMs: 120 },
  MADURA:      { frecuenciaHz: 1500, duracionMs: 150 },
  PODRIDA: { frecuenciaHz: 2000, duracionMs: 250 },
  PRUEBA:      { frecuenciaHz: 2000, duracionMs: 200 },
};
const DURACION_MAXIMA_SONIDO_S = 0.25;
// Lo que significa cada estado para quien se va a comer la fruta.
const APTITUD_POR_ESTADO = {
  FRESCA: "Apta para el consumo",
  MADURA: "Apta: consumir pronto",
  PODRIDA: "No apta para el consumo",
};
const CLAVE_AUDIO_GUARDADA = "nutrivision_audio_activo";

const estadoInterfaz = {
  modo: "LABORATORIO",
  muestras: [],
  filtroFruta: "TODAS",
  filtroEstado: "TODOS",
  versionAnalisis: null,   // versión del análisis que ya está pintado
  flujoCamara: null,
  consultando: false,
  estadoAnterior: null,    // para detectar cambios de estado y sonar el buzzer
  frutaActual: "—",        // fruta del último análisis (para el gemelo en vivo)
  mqtt: { cliente: null, config: null, conectado: false, ultimaTelemetriaMs: 0, visionPendiente: null },
};

// ---------------------------------------------------------------------------
// Audio real del buzzer (Web Audio API)
// ---------------------------------------------------------------------------
// Un oscilador de onda cuadrada suena parecido a un buzzer piezoeléctrico.
// Los navegadores solo permiten sonido después de una interacción del
// usuario, por eso el contexto de audio se crea con el primer clic.
const audio = {
  contexto: null,
  activo: localStorage.getItem(CLAVE_AUDIO_GUARDADA) !== "false",
};

function obtenerContextoAudio() {
  if (!audio.contexto) {
    const ContextoAudio = window.AudioContext || window.webkitAudioContext;
    if (!ContextoAudio) return null;
    audio.contexto = new ContextoAudio();
  }
  if (audio.contexto.state === "suspended") audio.contexto.resume();
  return audio.contexto;
}

/** Emite el pitido corto de un estado ("FRESCA", "MADURA", ...). */
function sonarBuzzer(tipo) {
  const sonido = SONIDOS_BUZZER[tipo];
  if (!audio.activo || !sonido) return;
  const contexto = obtenerContextoAudio();
  if (!contexto) return;

  const duracion = Math.min(sonido.duracionMs / 1000, DURACION_MAXIMA_SONIDO_S);
  const t0 = contexto.currentTime + 0.02;
  const oscilador = contexto.createOscillator();
  const volumen = contexto.createGain();
  oscilador.type = "square";
  oscilador.frequency.value = sonido.frecuenciaHz;
  // Envolvente corta para evitar "clics" al encender y apagar.
  volumen.gain.setValueAtTime(0, t0);
  volumen.gain.linearRampToValueAtTime(0.06, t0 + 0.01);
  volumen.gain.setValueAtTime(0.06, t0 + duracion - 0.02);
  volumen.gain.linearRampToValueAtTime(0, t0 + duracion);
  oscilador.connect(volumen).connect(contexto.destination);
  oscilador.start(t0);
  oscilador.stop(t0 + duracion);  // El oscilador se detiene justo al terminar.
}

function configurarAudio() {
  const boton = $("#boton-audio");
  const pintar = () => {
    boton.setAttribute("aria-pressed", String(audio.activo));
    boton.querySelector(".texto-audio").textContent = audio.activo ? "Audio" : "Silencio";
  };
  pintar();
  boton.addEventListener("click", () => {
    audio.activo = !audio.activo;
    localStorage.setItem(CLAVE_AUDIO_GUARDADA, String(audio.activo));
    pintar();
    if (audio.activo) sonarBuzzer("FRESCA");
  });
  // Desbloquea el audio con la primera interacción del usuario.
  document.addEventListener("pointerdown", () => obtenerContextoAudio(), { once: true });
}

/** En Modo Laboratorio el navegador hace de buzzer: suena al cambiar de estado. */
function sonarSiCambioEstado(modo, estado) {
  const anterior = estadoInterfaz.estadoAnterior;
  estadoInterfaz.estadoAnterior = estado;
  if (anterior === null || anterior === estado || modo !== "LABORATORIO") return;
  sonarBuzzer(estado);
}

// ---------------------------------------------------------------------------
// Utilidades
// ---------------------------------------------------------------------------
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

/** fetch + JSON con manejo de errores en español. */
async function pedirJSON(url, opciones = {}) {
  const respuesta = await fetch(url, {
    headers: opciones.body && !(opciones.body instanceof FormData) ? { "Content-Type": "application/json" } : {},
    ...opciones,
  });
  const datos = await respuesta.json().catch(() => ({}));
  if (!respuesta.ok || datos.ok === false) {
    throw new Error(datos.error || `Error ${respuesta.status} en ${url}`);
  }
  return datos;
}

function mostrarAviso(mensaje, tipo = "info") {
  const aviso = document.createElement("div");
  aviso.className = `aviso ${tipo === "error" ? "error" : ""}`;
  aviso.textContent = mensaje;
  $("#contenedor-avisos").appendChild(aviso);
  setTimeout(() => aviso.remove(), 3800);
}

const claseEstado = (estado) => (estado === "TARA APLICADA" ? "tara" : (estado || "espera").toLowerCase());
const porcentaje = (valor, decimales = 1) => (valor == null ? "—" : `${(valor * 100).toFixed(decimales)} %`);

// ---------------------------------------------------------------------------
// Pestañas
// ---------------------------------------------------------------------------
function configurarPestanas() {
  $$(".pestana").forEach((boton) => {
    boton.addEventListener("click", () => {
      $$(".pestana").forEach((b) => b.classList.toggle("activa", b === boton));
      $$(".vista").forEach((vista) => vista.classList.toggle("activa", vista.id === `vista-${boton.dataset.pestana}`));
    });
  });
}

// ---------------------------------------------------------------------------
// Modo de operación
// ---------------------------------------------------------------------------
function pintarModo(modo) {
  estadoInterfaz.modo = modo;
  $$(".selector-modo button").forEach((b) => {
    const activo = b.dataset.modo === modo;
    b.classList.toggle("activo", activo);
    b.setAttribute("aria-checked", activo);
  });
  $("#texto-origen-datos").textContent =
    modo === "WOKWI" ? "Datos reales del ESP32 (Wokwi)" : "Datos simulados (Laboratorio)";
}

function configurarSelectorModo() {
  $$(".selector-modo button").forEach((boton) => {
    boton.addEventListener("click", async () => {
      try {
        const { modo } = await pedirJSON("/api/modo", { method: "POST", body: JSON.stringify({ modo: boton.dataset.modo }) });
        pintarModo(modo);
        // Si el usuario eligió Laboratorio a mano, la página respeta esa
        // decisión y no vuelve sola a Wokwi aunque el ESP32 siga transmitiendo.
        estadoInterfaz.laboratorioElegidoAMano = modo === "LABORATORIO";
        mostrarAviso(modo === "WOKWI" ? "Modo IoT en Vivo: esperando al ESP32 de Wokwi" : "Modo Laboratorio Virtual 3D activado");
      } catch (error) {
        mostrarAviso(error.message, "error");
      }
    });
  });
}

// ---------------------------------------------------------------------------
// Consulta periódica del estado
// ---------------------------------------------------------------------------
async function consultarEstado() {
  if (estadoInterfaz.consultando) return;
  estadoInterfaz.consultando = true;
  try {
    const version = estadoInterfaz.versionAnalisis ?? "";
    const estado = await pedirJSON(`/api/estado?version_analisis=${version}`);
    pintarEstado(estado);
  } catch {
    $("#aviso-modo").textContent = "Sin conexión con el servidor Flask";
  } finally {
    estadoInterfaz.consultando = false;
  }
}

function pintarEstado(estado) {
  if (estado.modo !== estadoInterfaz.modo) pintarModo(estado.modo);

  // Píldora de conexión Wokwi. El ESP32 está CONECTADO si el servidor lo ve
  // o si a esta página le está llegando su telemetría por MQTT (la página
  // habla con el broker directamente, sin pasar por el servidor).
  const vistoPorPagina = telemetriaMqttVigente();
  const conectado = estado.conexion_wokwi === "CONECTADO" || vistoPorPagina;
  const pildora = $("#pildora-wokwi");
  pildora.classList.toggle("conectado", conectado);
  pildora.classList.toggle("desconectado", !conectado);
  pildora.querySelector(".texto").textContent = conectado ? "Wokwi CONECTADO" : "Wokwi DESCONECTADO";
  pildora.title = conectado
    ? `ESP32 conectado por ${estado.conexion_wokwi === "CONECTADO" ? estado.canal_esp32 : "MQTT"}`
    : "ESP32 de Wokwi desconectado";

  const analisis = estado.ultimo_analisis;
  estadoInterfaz.frutaActual = analisis ? analisis.fruta_predicha : "—";

  // Si la telemetría MQTT está llegando, ella ya pintó lecturas, gemelo y
  // gráficas (es más reciente que este dato del servidor).
  const enVivoPorMqtt = estado.modo === "WOKWI" && telemetriaMqttVigente();
  if (!enVivoPorMqtt) {
    pintarLecturas(estado.lectura_actual, estado.estado_diagnosticado);
    actualizarGraficas(estado.historial);
  }

  const avisoModo = estado.modo === "WOKWI"
    ? (conectado
      ? (enVivoPorMqtt ? "ESP32 en tiempo real por MQTT ⚡" : `ESP32 sincronizado hace ${estado.segundos_desde_ultima_sincronizacion} s (${estado.canal_esp32 || "HTTP"})`)
      : "Esperando al ESP32… inicia la simulación en Wokwi")
    : "Laboratorio virtual · peso y gas simulados";
  $("#aviso-modo").textContent = avisoModo;

  sonarSiCambioEstado(estado.modo, estado.estado_diagnosticado);
  pintarTelegram(estado.telegram);

  // Panel del ESP32: solo se muestra lo que reporta el ESP32 si está
  // CONECTADO; un dato de hace minutos confundiría al usuario.
  if (conectado) {
    $("#estado-reportado").textContent = estado.estado_reportado_esp32 || "—";
    $("#alerta-enviada").textContent = estado.alerta_enviada_esp32 ? "Sí" : "No";
  } else {
    $("#estado-reportado").textContent = estado.modo === "LABORATORIO"
      ? "Sin conexión (usando Modo Laboratorio)" : "Sin conexión (esperando al ESP32)";
    $("#alerta-enviada").textContent = "—";
  }
  $("#ultima-sync").textContent = estado.segundos_desde_ultima_sincronizacion == null
    ? "nunca" : `hace ${estado.segundos_desde_ultima_sincronizacion} s`;
  $("#total-pruebas").textContent = estado.total_pruebas;
  $("#texto-cola").textContent = estado.comandos_pendientes.length
    ? `En cola: ${estado.comandos_pendientes.join(", ")}` : "Cola vacía";

  // Panel de visión: si llegó una versión nueva (con imágenes) se pinta todo
  // y se coloca la fruta 3D; si no, solo se refrescan los datos (en Wokwi el
  // diagnóstico cambia con cada sincronización del ESP32).
  if (analisis) {
    const esNuevo = analisis.version !== estadoInterfaz.versionAnalisis;
    pintarAnalisis(analisis, esNuevo);
  }
}

/** Lecturas flotantes + gemelo 3D (las usan el servidor y la telemetría MQTT). */
function pintarLecturas(lectura, diagnostico) {
  $("#lectura-peso").textContent = Number(lectura.peso_gramos).toFixed(1);
  $("#lectura-gas").textContent = lectura.gas_adc;
  $("#lectura-voltaje").textContent = Number(lectura.voltaje_adc).toFixed(3);
  const etiquetaEstado = $("#lectura-estado");
  etiquetaEstado.textContent = diagnostico;
  etiquetaEstado.className = `etiqueta-estado ${claseEstado(diagnostico)}`;
  const aptitud = $("#lectura-aptitud");
  aptitud.textContent = APTITUD_POR_ESTADO[diagnostico] || "";
  aptitud.className = `aptitud ${claseEstado(diagnostico)}`;
  actualizarGemelo({
    peso: lectura.peso_gramos,
    gas: lectura.gas_adc,
    estado: diagnostico,
    fruta: estadoInterfaz.frutaActual,
  });
}

// ---------------------------------------------------------------------------
// Tiempo real con MQTT (navegador <-> broker <-> ESP32)
// ---------------------------------------------------------------------------
function telemetriaMqttVigente() {
  return performance.now() - estadoInterfaz.mqtt.ultimaTelemetriaMs < VIGENCIA_TELEMETRIA_MQTT_MS;
}

function pintarPildoraTiempoReal() {
  const pildora = $("#pildora-tiempo-real");
  const { conectado } = estadoInterfaz.mqtt;
  pildora.classList.toggle("conectado", conectado);
  pildora.classList.toggle("desconectado", !conectado);
  pildora.querySelector(".texto").textContent = conectado ? "MQTT ⚡" : "MQTT ✕";
}

/** Destello corto de la píldora: "llegó un dato ahora mismo". */
function latidoTiempoReal() {
  const pildora = $("#pildora-tiempo-real");
  pildora.classList.add("latido");
  setTimeout(() => pildora.classList.remove("latido"), 80);
}

/** Un mensaje de telemetría del ESP32: se pinta al instante (sin servidor). */
function recibirTelemetria(datos) {
  estadoInterfaz.mqtt.ultimaTelemetriaMs = performance.now();
  if (estadoInterfaz.modo !== "WOKWI") {
    // El ESP32 está transmitiendo pero el panel sigue en Laboratorio (por
    // ejemplo, si el servidor no alcanzó a verlo): se cambia solo a Wokwi.
    activarModoWokwiPorTelemetria();
    return;
  }
  latidoTiempoReal();
  // El ESP32 calcula el estado con las MISMAS reglas que el servidor.
  pintarLecturas(datos, datos.estado_esp32 || "ESPERA");
  agregarPuntoEnVivo(datos);
}

/** Pide al servidor el Modo IoT en Vivo (como máximo una vez cada 10 s). */
async function activarModoWokwiPorTelemetria() {
  if (estadoInterfaz.laboratorioElegidoAMano) return;
  const ahora = performance.now();
  if (ahora - (estadoInterfaz.mqtt.ultimoCambioAutomaticoMs || -Infinity) < 10000) return;
  estadoInterfaz.mqtt.ultimoCambioAutomaticoMs = ahora;
  try {
    await pedirJSON("/api/modo", { method: "POST", body: JSON.stringify({ modo: "WOKWI" }) });
    pintarModo("WOKWI");
    mostrarAviso("ESP32 de Wokwi detectado: Modo IoT en Vivo ⚡");
  } catch { /* se reintenta con la próxima telemetría */ }
}

// [OBJETIVO 3] [CRITERIO 7] La página se suscribe al broker MQTT (WebSocket) y ve al ESP32 en vivo.
async function conectarTiempoReal() {
  pintarPildoraTiempoReal();
  if (!window.mqtt) return;
  try {
    const { mqtt: config } = await pedirJSON("/api/config");
    if (!config.activo) return;
    estadoInterfaz.mqtt.config = config;
    const cliente = window.mqtt.connect(config.url_websocket, {
      clientId: `nutrivision-web-${Math.random().toString(16).slice(2, 10)}`,
      reconnectPeriod: 2000,
      connectTimeout: 6000,
      clean: true,
    });
    estadoInterfaz.mqtt.cliente = cliente;
    cliente.on("connect", () => {
      estadoInterfaz.mqtt.conectado = true;
      cliente.subscribe([config.tema_telemetria, config.tema_presencia]);
      pintarPildoraTiempoReal();
      if (estadoInterfaz.mqtt.visionPendiente) publicarVisionMqtt(estadoInterfaz.mqtt.visionPendiente);
    });
    const alPerderConexion = () => { estadoInterfaz.mqtt.conectado = false; pintarPildoraTiempoReal(); };
    cliente.on("close", alPerderConexion);
    cliente.on("offline", alPerderConexion);
    cliente.on("message", (tema, contenido) => {
      const texto = contenido.toString();
      if (tema === config.tema_presencia) {
        if (texto === "online" && estadoInterfaz.modo !== "WOKWI") mostrarAviso("ESP32 de Wokwi en línea ⚡");
        return;
      }
      try { recibirTelemetria(JSON.parse(texto)); } catch { /* mensaje ajeno: se ignora */ }
    });
  } catch {
    pintarPildoraTiempoReal();
  }
}

// [OBJETIVO 3] [CRITERIO 7] La página también le manda la fruta al ESP32 (camino de respaldo).
/**
 * Envía al ESP32 la fruta que muestra la página (fruta, % de manchas y % de
 * moho), RETENIDA en el broker: si el ESP32 se conecta después, la recibe
 * igual. Es un segundo camino además del servidor: así la OLED de Wokwi
 * siempre muestra la misma fruta que la página, aunque el MQTT del servidor
 * falle. La versión evita que el ESP32 aplique dos veces el mismo análisis.
 */
function publicarVisionMqtt(analisis) {
  const { cliente, conectado, config } = estadoInterfaz.mqtt;
  if (!cliente || !conectado || !config?.tema_vision) {
    estadoInterfaz.mqtt.visionPendiente = analisis;  // se envía al conectar
    return;
  }
  estadoInterfaz.mqtt.visionPendiente = null;
  cliente.publish(config.tema_vision, JSON.stringify({
    fruta: analisis.fruta_predicha,
    porcentaje_manchas: Math.round(analisis.porcentaje_manchas * 10) / 10,
    porcentaje_moho: Math.round(analisis.porcentaje_moho * 10) / 10,
    version: analisis.version,
    marca_tiempo: Date.now() / 1000,
  }), { qos: 1, retain: true });
}

/** Publica el comando directo al ESP32 (llega en ~0,1-0,3 s). */
function publicarComandoMqtt(comando) {
  const { cliente, conectado, config } = estadoInterfaz.mqtt;
  if (!cliente || !conectado || estadoInterfaz.modo !== "WOKWI") return false;
  cliente.publish(config.tema_comandos, JSON.stringify({ comando, marca_tiempo: Date.now() / 1000 }), { qos: 1 });
  return true;
}

// ---------------------------------------------------------------------------
// Bot de Telegram
// ---------------------------------------------------------------------------
function pintarTelegram(telegram) {
  if (!telegram) return;
  const punto = $("#telegram-punto");
  punto.classList.toggle("activo", telegram.configurado && telegram.escuchando);
  punto.classList.toggle("error", !telegram.configurado);
  $("#telegram-nombre").textContent = telegram.usuario_bot ? `@${telegram.usuario_bot}` : "Bot de Telegram";
  if (!telegram.configurado) {
    $("#telegram-detalle").textContent =
      "Sin configurar: en Render → Environment agrega TELEGRAM_TOKEN y TELEGRAM_CHAT_ID";
    return;
  }
  const partes = [
    telegram.escuchando ? "activo" : "conectando…",
    `avisos: ${telegram.modo_notificacion}`,
    `${telegram.mensajes_enviados} enviados`,
  ];
  if (telegram.recordatorios_pendientes) partes.push(`${telegram.recordatorios_pendientes} recordatorio(s)`);
  if (telegram.ultimo_envio) partes.push(`último ${telegram.ultimo_envio}`);
  $("#telegram-detalle").textContent = partes.join(" · ");
}

const CLAVE_REPORTE_GUARDADA = "nutrivision_clave_reporte";

async function enviarReporteTelegram(boton) {
  boton.disabled = true;
  const textoOriginal = boton.textContent;
  boton.textContent = "Enviando…";
  const intentar = (clave) => pedirJSON("/api/telegram/reporte", {
    method: "POST", headers: clave ? { "X-Report-Key": clave } : {},
  });
  try {
    try {
      await intentar(sessionStorage.getItem(CLAVE_REPORTE_GUARDADA));
    } catch (error) {
      // En Render el envío manual está protegido con TELEGRAM_REPORT_KEY.
      if (!error.message.includes("Clave")) throw error;
      const clave = window.prompt("Clave de reportes de Telegram (TELEGRAM_REPORT_KEY)");
      if (!clave) return;
      await intentar(clave);
      sessionStorage.setItem(CLAVE_REPORTE_GUARDADA, clave);
    }
    mostrarAviso("Reporte enviado a Telegram ✈️");
  } catch (error) {
    mostrarAviso(error.message, "error");
  } finally {
    boton.disabled = false;
    boton.textContent = textoOriginal;
  }
}

// ---------------------------------------------------------------------------
// Panel de visión artificial
// ---------------------------------------------------------------------------
function pintarVeredicto(selector, valor) {
  const caja = $(selector);
  caja.classList.remove("acierto", "error", "sin-referencia");
  caja.classList.add(valor === "ACIERTO" ? "acierto" : valor === "ERROR" ? "error" : "sin-referencia");
  // "EN ESPERA": sin peso no se puede juzgar el estado.
  caja.querySelector("strong").textContent = valor || "—";
}

function pintarAnalisis(analisis, esNuevo = true) {
  const muestra = analisis.muestra;
  pintarDatosAnalisis(analisis);
  if (!esNuevo) return;
  estadoInterfaz.versionAnalisis = analisis.version;
  publicarVisionMqtt(analisis);  // la OLED de Wokwi muestra la misma fruta

  const fotoReal = $("#foto-real");
  fotoReal.src = muestra ? `/${muestra.ruta_imagen}` : `data:image/jpeg;base64,${analisis.imagen_original_base64 || ""}`;
  fotoReal.classList.add("visible");
  const fotoMascara = $("#foto-mascara");
  fotoMascara.src = `data:image/png;base64,${analisis.imagen_anotada_base64}`;
  fotoMascara.classList.add("visible");
  $(".tarjeta-comparacion figure figcaption").textContent = muestra ? `Foto real del dataset · #${muestra.id}` : describirAislamiento(analisis);
  $("#origen-analisis").textContent = muestra ? `Muestra ${muestra.id} · ${muestra.archivo_origen.slice(0, 34)}` : "Foto propia";
  // El aspecto de la fruta 3D sigue lo que VE la cámara (estado por manchas).
  colocarFruta(analisis.fruta_predicha, analisis.porcentaje_manchas, analisis.estado_por_vision, analisis.porcentaje_moho);
}

/** Cómo se separó la fruta del fondo en una foto propia (aislador_fruta.py). */
function describirAislamiento(analisis) {
  const detector = analisis.fruta_detector
    ? `detector YOLOX (${analisis.fruta_detector} ${porcentaje(analisis.confianza_detector)})`
    : "";
  switch (analisis.metodo_aislamiento) {
    case "detector+grabcut": return `Fruta aislada con ${detector} + GrabCut`;
    case "grabcut_central": return "Fruta aislada con GrabCut (centro de la foto)";
    default: return "Foto propia sobre fondo claro";
  }
}

/** Datos numéricos y veredictos (se refrescan en cada consulta). */
function pintarDatosAnalisis(analisis) {
  const muestra = analisis.muestra;

  $("#dato-fruta").textContent = analisis.fruta_predicha;
  $("#dato-confianza").textContent = `confianza ${porcentaje(analisis.confianza)}`;
  $("#barra-confianza").style.width = `${analisis.confianza * 100}%`;
  $("#dato-fruta-real").textContent = muestra ? muestra.fruta : "Sin etiqueta";
  $("#dato-estado-real").textContent = muestra ? `estado real ${muestra.estado_real}` : "foto sin referencia";
  $("#dato-manchas").textContent = `${analisis.porcentaje_manchas.toFixed(1)} %`;
  $("#dato-estado-vision").textContent =
    `moho ${(analisis.porcentaje_moho ?? 0).toFixed(1)} % · por visión: ${analisis.estado_por_vision}`;

  const datoEstado = $("#dato-estado");
  datoEstado.textContent = analisis.estado_diagnosticado;
  datoEstado.className = claseEstado(analisis.estado_diagnosticado);
  $("#dato-aptitud").textContent = APTITUD_POR_ESTADO[analisis.estado_diagnosticado]
    ? `${APTITUD_POR_ESTADO[analisis.estado_diagnosticado]} · manchas + moho + gas`
    : "manchas + moho + gas (reglas del firmware)";
  $("#dato-calorias").textContent = `${analisis.nutricion.calorias_kcal.toFixed(1)} kcal`;
  $("#dato-azucares").textContent = `${analisis.nutricion.azucares_g.toFixed(1)} g`;
  const sinPeso = analisis.estado_diagnosticado === "ESPERA" || analisis.estado_diagnosticado === "TARA APLICADA";
  $("#dato-peso-usado").textContent = sinPeso
    ? "sin fruta sobre la báscula"
    : `para ${analisis.lectura_usada.peso_gramos.toFixed(1)} g medidos (en vivo)`;

  pintarVeredicto("#veredicto-fruta", analisis.veredicto_fruta);
  pintarVeredicto("#veredicto-estado", analisis.veredicto_estado);
}

// ---------------------------------------------------------------------------
// Acciones: dataset, foto, cámara
// ---------------------------------------------------------------------------
async function seleccionarMuestra(cuerpo) {
  const boton = $("#boton-fruta-aleatoria");
  boton.disabled = true;
  try {
    const { analisis, modo } = await pedirJSON("/api/dataset/seleccionar", { method: "POST", body: JSON.stringify(cuerpo) });
    pintarAnalisis(analisis);
    const m = analisis.muestra;
    mostrarAviso(`${m.fruta} ${m.estado_real.toLowerCase()} (#${m.id}) → red: ${analisis.fruta_predicha} · ${analisis.veredicto_fruta}`);
    if (modo === "WOKWI") mostrarAviso("Ajusta el peso en el HX711 de Wokwi: el diagnóstico se completa al sincronizar.");
    return analisis;
  } catch (error) {
    mostrarAviso(error.message, "error");
    return null;
  } finally {
    boton.disabled = false;
  }
}

async function analizarFoto(cuerpo) {
  try {
    const opciones = cuerpo instanceof FormData
      ? { method: "POST", body: cuerpo }
      : { method: "POST", body: JSON.stringify(cuerpo) };
    const { analisis } = await pedirJSON("/api/vision/subir", opciones);
    pintarAnalisis(analisis);
    $$(".pestana")[0].click();
    mostrarAviso(`Foto analizada: ${analisis.fruta_predicha} (${porcentaje(analisis.confianza)})`);
  } catch (error) {
    mostrarAviso(error.message, "error");
  }
}

// [OBJETIVO 3] Botones: fruta aleatoria, subir foto, cámara web y control remoto del ESP32.
function configurarAcciones() {
  $("#boton-fruta-aleatoria").addEventListener("click", () => seleccionarMuestra({ aleatoria: true }));

  $("#entrada-foto").addEventListener("change", (evento) => {
    const archivo = evento.target.files[0];
    if (!archivo) return;
    const formulario = new FormData();
    formulario.append("foto", archivo);
    analizarFoto(formulario);
    evento.target.value = "";
  });

  const modal = $("#modal-camara");
  $("#boton-camara").addEventListener("click", async () => {
    try {
      estadoInterfaz.flujoCamara = await navigator.mediaDevices.getUserMedia({ video: { width: 640, height: 480 } });
      $("#video-camara").srcObject = estadoInterfaz.flujoCamara;
      modal.showModal();
    } catch {
      mostrarAviso("No se pudo abrir la cámara (permiso denegado o no disponible).", "error");
    }
  });
  const cerrarCamara = () => {
    estadoInterfaz.flujoCamara?.getTracks().forEach((pista) => pista.stop());
    estadoInterfaz.flujoCamara = null;
    if (modal.open) modal.close();
  };
  $("#cerrar-camara").addEventListener("click", cerrarCamara);
  modal.addEventListener("close", cerrarCamara);
  $("#boton-capturar").addEventListener("click", () => {
    const video = $("#video-camara");
    const lienzo = document.createElement("canvas");
    lienzo.width = video.videoWidth;
    lienzo.height = video.videoHeight;
    lienzo.getContext("2d").drawImage(video, 0, 0);
    cerrarCamara();
    analizarFoto({ imagen_base64: lienzo.toDataURL("image/jpeg", 0.9) });
  });

  $("#boton-telegram").addEventListener("click", (evento) => enviarReporteTelegram(evento.currentTarget));

  // Comandos remotos.
  $$(".boton-control").forEach((boton) => {
    boton.addEventListener("click", async () => {
      const comando = boton.dataset.comando;
      try {
        // Camino rápido: la página publica el comando directo al ESP32 por
        // MQTT y avisa al servidor (para que registre la tara, etc.).
        const entregadoPorMqtt = publicarComandoMqtt(comando);
        const respuesta = await pedirJSON("/api/comando", {
          method: "POST", body: JSON.stringify({ comando, entregado_por_mqtt: entregadoPorMqtt }),
        });
        animarComando(comando);
        if (comando === "buzzer") sonarBuzzer("PRUEBA");
        boton.classList.add("enviado");
        setTimeout(() => boton.classList.remove("enviado"), 800);
        if (estadoInterfaz.modo !== "WOKWI") {
          mostrarAviso(`${respuesta.descripcion}: aplicado en el laboratorio virtual`);
        } else if (respuesta.canal === "MQTT") {
          mostrarAviso(`${respuesta.descripcion}: entregado al ESP32 al instante ⚡`);
        } else if (respuesta.esp32_conectado) {
          mostrarAviso(`${respuesta.descripcion}: enviado al ESP32 (HTTP, próxima sincronización)`);
        } else {
          mostrarAviso(`${respuesta.descripcion}: en cola, pero el ESP32 está desconectado (caduca en 10 s)`, "error");
        }
      } catch (error) {
        mostrarAviso(error.message, "error");
      }
    });
  });
}

// ---------------------------------------------------------------------------
// Galería
// ---------------------------------------------------------------------------
async function cargarGaleria() {
  const { muestras } = await pedirJSON("/api/dataset");
  estadoInterfaz.muestras = muestras;
  pintarGaleria();

  $$(".grupo-filtro").forEach((grupo) => {
    grupo.addEventListener("click", (evento) => {
      const chip = evento.target.closest(".chip");
      if (!chip) return;
      grupo.querySelectorAll(".chip").forEach((c) => c.classList.toggle("activo", c === chip));
      if (grupo.dataset.filtro === "fruta") estadoInterfaz.filtroFruta = chip.dataset.valor;
      else estadoInterfaz.filtroEstado = chip.dataset.valor;
      pintarGaleria();
    });
  });
}

function pintarGaleria() {
  const { muestras, filtroFruta, filtroEstado } = estadoInterfaz;
  const visibles = muestras.filter((m) =>
    (filtroFruta === "TODAS" || m.fruta === filtroFruta) && (filtroEstado === "TODOS" || m.estado_real === filtroEstado));

  $("#contador-galeria").textContent = `${visibles.length} de ${muestras.length} fotos`;
  const rejilla = $("#rejilla-galeria");
  rejilla.replaceChildren(...visibles.map((m) => {
    const item = document.createElement("button");
    item.className = "item-galeria";
    item.title = `Colocar muestra #${m.id} en la báscula`;
    item.innerHTML = `
      <img src="/${m.ruta_imagen}" alt="${m.fruta} ${m.estado_real}" loading="lazy">
      <div class="pie"><b>#${m.id} ${m.fruta}</b><small class="${claseEstado(m.estado_real)}">${m.estado_real}</small></div>`;
    item.addEventListener("click", async () => {
      $$(".pestana")[0].click();
      await seleccionarMuestra({ id: m.id });
    });
    return item;
  }));
}

// ---------------------------------------------------------------------------
// Arranque
// ---------------------------------------------------------------------------
async function iniciar() {
  configurarPestanas();
  configurarAudio();
  configurarSelectorModo();
  configurarAcciones();
  crearGraficas();
  iniciarGemelo($("#contenedor-3d"));

  try {
    await cargarGaleria();
  } catch (error) {
    mostrarAviso(`No se pudo cargar el dataset: ${error.message}`, "error");
  }
  conectarTiempoReal();
  await consultarEstado();
  setInterval(consultarEstado, INTERVALO_CONSULTA_MS);
}

iniciar();
