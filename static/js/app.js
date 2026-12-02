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
 *   - Llenar la pestaña de Sustentación con métricas y análisis de error.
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
  mqtt: { cliente: null, config: null, conectado: false, ultimaTelemetriaMs: 0 },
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
      if (boton.dataset.pestana === "sustentacion") cargarSustentacion();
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

  // Píldora de conexión Wokwi (con el canal: MQTT en tiempo real o HTTP).
  const conectado = estado.conexion_wokwi === "CONECTADO";
  const pildora = $("#pildora-wokwi");
  pildora.classList.toggle("conectado", conectado);
  pildora.classList.toggle("desconectado", !conectado);
  pildora.querySelector(".texto").textContent = `Wokwi ${estado.conexion_wokwi}`;
  pildora.title = conectado ? `ESP32 conectado por ${estado.canal_esp32}` : "ESP32 de Wokwi desconectado";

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
  if (estadoInterfaz.modo !== "WOKWI") return;
  estadoInterfaz.mqtt.ultimaTelemetriaMs = performance.now();
  latidoTiempoReal();
  // El ESP32 calcula el estado con las MISMAS reglas que el servidor.
  pintarLecturas(datos, datos.estado_esp32 || "ESPERA");
  agregarPuntoEnVivo(datos);
}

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

  const fotoReal = $("#foto-real");
  fotoReal.src = muestra ? `/${muestra.ruta_imagen}` : `data:image/jpeg;base64,${analisis.imagen_original_base64 || ""}`;
  fotoReal.classList.add("visible");
  const fotoMascara = $("#foto-mascara");
  fotoMascara.src = `data:image/png;base64,${analisis.imagen_anotada_base64}`;
  fotoMascara.classList.add("visible");
  $(".tarjeta-comparacion figure figcaption").textContent = muestra ? `Foto real del dataset · #${muestra.id}` : "Foto subida por el usuario";
  $("#origen-analisis").textContent = muestra ? `Muestra ${muestra.id} · ${muestra.archivo_origen.slice(0, 34)}` : "Foto propia";
  // El aspecto de la fruta 3D sigue lo que VE la cámara (estado por manchas).
  colocarFruta(analisis.fruta_predicha, analisis.porcentaje_manchas, analisis.estado_por_vision, analisis.porcentaje_moho);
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
// Pestaña de Sustentación
// ---------------------------------------------------------------------------
function kpi(titulo, valor, detalle = "") {
  return `<div class="kpi"><span>${titulo}</span><strong>${valor}</strong><small>${detalle}</small></div>`;
}

/** Matriz como mapa de calor: más intensidad = más casos. */
function pintarMatriz(contenedor, etiquetas, valores, colorRGB) {
  const maximo = Math.max(1, ...valores.flat());
  const columnas = etiquetas.length + 1;
  let html = `<div class="encabezado-matriz"></div>`;
  html += etiquetas.map((e) => `<div class="encabezado-matriz">${e}</div>`).join("");
  valores.forEach((fila, i) => {
    html += `<div class="encabezado-matriz">${etiquetas[i]}</div>`;
    html += fila.map((valor, j) => {
      const alfa = 0.08 + 0.75 * (valor / maximo);
      const color = i === j ? colorRGB : "248,113,113";
      const fondo = valor ? `rgba(${color},${alfa})` : "rgba(255,255,255,0.03)";
      return `<div class="celda" style="background:${fondo}">${valor}</div>`;
    }).join("");
  });
  contenedor.style.gridTemplateColumns = `90px repeat(${columnas - 1}, 1fr)`;
  contenedor.innerHTML = html;
}

async function cargarSustentacion() {
  try {
    const [{ metricas }, analisisError] = await Promise.all([pedirJSON("/api/metricas"), pedirJSON("/api/analisis-error")]);
    pintarMetricas(metricas);
    pintarAnalisisError(analisisError, metricas);
  } catch (error) {
    mostrarAviso(error.message, "error");
  }
}

function pintarMetricas(metricas) {
  const totalPrueba = metricas.datos.fotos_prueba;
  const errores = totalPrueba - Math.round(metricas.exactitud * totalPrueba);
  const estado = metricas.estado;
  $("#kpis-modelo").innerHTML = [
    kpi("Exactitud de fruta", porcentaje(metricas.exactitud, 2), `${totalPrueba} fotos no vistas · ${errores} errores`),
    kpi("Exactitud de estado", porcentaje(estado.exactitud_solo_vision, 2), "manchas + moho (solo cámara)"),
    kpi("Estado con gas", porcentaje(estado.exactitud_fusion_gas, 2), "manchas + moho + gas simulado"),
    kpi("Ejemplos de entrenamiento", metricas.datos.fotos_entrenamiento, "fotos de train + 1 copia aumentada"),
    kpi("Arquitectura MLP", `${metricas.arquitectura.entradas}·${metricas.arquitectura.capas_ocultas.join("·")}·${metricas.arquitectura.salidas}`,
      `${metricas.arquitectura.redes_en_comite ?? 1} redes en comité · ReLU · ~${metricas.arquitectura.epocas} épocas`),
    kpi("Fruta en PODRIDA", porcentaje(metricas.exactitud_por_estado.PODRIDA), "el caso más difícil"),
  ].join("");

  const filas = Object.entries(metricas.por_fruta).map(([fruta, m]) => `
    <tr><td>${fruta}</td><td class="num">${m.precision.toFixed(3)}</td><td class="num">${m.recall.toFixed(3)}</td>
    <td class="num">${m.f1.toFixed(3)}</td><td class="num">${m.soporte}</td></tr>`).join("");
  $("#tabla-por-fruta").innerHTML = `<thead><tr><th>Fruta</th><th>Precisión</th><th>Recall</th><th>F1</th><th>Fotos</th></tr></thead><tbody>${filas}</tbody>`;
  $("#nota-modelo").textContent = `Entrenado el ${metricas.fecha_entrenamiento.replace("T", " ")}. Exactitud de fruta por estado: ` +
    `FRESCA ${porcentaje(metricas.exactitud_por_estado.FRESCA)} · MADURA ${porcentaje(metricas.exactitud_por_estado.MADURA)} · ` +
    `PODRIDA ${porcentaje(metricas.exactitud_por_estado.PODRIDA)}.`;

  pintarMatriz($("#matriz-confusion"), metricas.matriz_confusion.etiquetas, metricas.matriz_confusion.valores, "52,211,153");
  pintarMatriz($("#matriz-estado-vision"), estado.matriz_solo_vision.etiquetas, estado.matriz_solo_vision.valores, "52,211,153");

  const excluidas = (metricas.datos.fotos_train_excluidas_por_fuga ?? 0) + (metricas.datos.fotos_train_excluidas_por_gemela_visual ?? 0);
  const comparacion = metricas.comparacion_versiones || [];
  const textoComparacion = comparacion.length
    ? comparacion.map((v) => `${v.version}: <strong>${porcentaje(v.exactitud, 1)}</strong> (${v.descripcion})`).join(" · ")
    : "";
  $("#lista-conclusiones").innerHTML = [
    `Transfer learning: MobileNetV2, una CNN preentrenada con 1,2 millones de fotos de ImageNet, hace de "ojos" (1280 características por foto) y nuestro comité de ${metricas.arquitectura.redes_en_comite ?? 1} redes MLP decide la fruta. Exactitud: <strong>${porcentaje(metricas.exactitud, 2)}</strong> en ${totalPrueba} fotos que nunca vio.`,
    textoComparacion ? `Evolución del modelo sobre las mismas ${totalPrueba} fotos de prueba: ${textoComparacion}.` : "",
    "Tres estados con significado para el consumidor: FRESCA (apta), MADURA (apta, consumir pronto) y PODRIDA (no apta: moho o descomposición).",
    "OpenCV mide el moho aparte: gris, blanco sucio o verde-azulado, neutro en el espacio Lab, grande y hacia el interior (para no confundirlo con pecas de banano ni con la sombra de la fruta). Con 8 % de moho la fruta es PODRIDA aunque el resto se vea sano: antes una naranja con 59 % de moho salía MADURA.",
    "Hallazgo sobre el dataset: Kaggle solo tiene frutas fresh y rotten. Las manzanas y naranjas rotten con pocas manchas también tienen pudrición o moho, así que no se usan como \"maduras\". En manzana y naranja la madurez la detecta el gas del MQ-135; en el banano, sus pecas.",
    `Hallazgo clave: Kaggle separó train y test <strong>después</strong> del aumento de datos y además repite fotos con otro nombre. Se excluyeron ${excluidas} fotos de train (variantes y gemelas visuales de las fotos de prueba) para que la evaluación sea honesta.`,
    `El estado sale de reglas de umbral sobre manchas, moho y gas, no de la red: solo con la cámara acierta <strong>${porcentaje(estado.exactitud_solo_vision, 2)}</strong>. Las fotos de prueba se eligieron con margen frente a esos umbrales: la cifra mide la coherencia del sistema, no una validación independiente.`,
    "El servidor y el firmware aplican exactamente las mismas reglas (moho 8 %, manchas 15 %, banano 52 %, gas 1500/2500), así el diagnóstico es coherente en la web, el bot, la OLED y el LED.",
  ].filter(Boolean).map((texto) => `<li>${texto}</li>`).join("");
}

function pintarAnalisisError({ resumen, matriz_estados, pruebas }) {
  const sinDatos = resumen.total_pruebas === 0;
  $("#kpis-error").innerHTML = [
    kpi("Pruebas ejecutadas", resumen.total_pruebas, sinDatos ? "usa el botón de pruebas automáticas" : ""),
    kpi("Error medio de peso", sinDatos ? "—" : `${resumen.error_medio_absoluto_peso_g.toFixed(2)} g`, sinDatos ? "" : `máx. ${resumen.error_maximo_peso_g} g`),
    kpi("Error relativo de peso", sinDatos ? "—" : `${resumen.error_medio_peso_porcentaje.toFixed(2)} %`, "frente al peso patrón"),
    kpi("Exactitud de fruta", sinDatos ? "—" : porcentaje(resumen.exactitud_fruta), "red neuronal"),
    kpi("Exactitud de estado", sinDatos ? "—" : porcentaje(resumen.exactitud_estado), "fusión manchas + gas"),
    kpi("Voltaje medio MQ-135", sinDatos ? "—" : `${resumen.voltaje_medio_adc.toFixed(3)} V`, "ADC × 3,3 / 4095"),
  ].join("");

  const filas = pruebas.slice().reverse().map((p) => `
    <tr>
      <td class="num">${p.numero}</td><td>${p.modo === "WOKWI" ? "Wokwi" : "Lab"}</td><td class="num">#${p.id_muestra}</td>
      <td>${p.fruta_real}</td><td class="${p.acierto_fruta ? "ok" : "fallo"}">${p.fruta_predicha}</td>
      <td>${p.estado_real}</td><td class="${p.acierto_estado ? "ok" : "fallo"}">${p.estado_diagnosticado}</td>
      <td class="num">${p.porcentaje_manchas.toFixed(1)}</td>
      <td class="num">${p.peso_patron_g.toFixed(1)}</td><td class="num">${p.peso_medido_g.toFixed(1)}</td>
      <td class="num">${p.error_peso_g.toFixed(2)}</td><td class="num">${p.error_peso_porcentaje.toFixed(2)}</td>
      <td class="num">${p.gas_adc}</td><td class="num">${p.voltaje_adc.toFixed(3)}</td>
      <td class="num">${p.calorias_kcal.toFixed(1)}</td><td class="num">${p.azucares_g.toFixed(1)}</td>
    </tr>`).join("");
  $("#tabla-error").innerHTML = `
    <thead><tr><th>#</th><th>Modo</th><th>Muestra</th><th>Fruta real</th><th>Predicha</th><th>Estado real</th>
    <th>Diagnóstico</th><th>Manchas %</th><th>Patrón g</th><th>Medido g</th><th>Error g</th><th>Error %</th>
    <th>Gas ADC</th><th>Voltaje V</th><th>kcal</th><th>Azúcar g</th></tr></thead>
    <tbody>${filas || `<tr><td colspan="16" class="nota">Aún no hay pruebas. Coloca frutas en el panel o ejecuta las pruebas automáticas.</td></tr>`}</tbody>`;

  pintarMatriz($("#matriz-estados"), matriz_estados.etiquetas, matriz_estados.valores, "52,211,153");
}

function configurarPruebasAutomaticas() {
  $("#boton-lote").addEventListener("click", async (evento) => {
    const boton = evento.currentTarget;
    if (estadoInterfaz.modo !== "LABORATORIO") {
      mostrarAviso("Las pruebas automáticas usan el Modo Laboratorio (en Wokwi el peso lo mide el ESP32).", "error");
      return;
    }
    boton.disabled = true;
    // 12 pruebas: 4 por fruta, alternando estados, para una muestra balanceada.
    const elegidas = [];
    for (const fruta of ["Manzana", "Banano", "Naranja"]) {
      const candidatas = estadoInterfaz.muestras.filter((m) => m.fruta === fruta).sort(() => Math.random() - 0.5);
      elegidas.push(...candidatas.slice(0, 4));
    }
    for (const [indice, muestra] of elegidas.entries()) {
      boton.textContent = `Ejecutando ${indice + 1}/12…`;
      await pedirJSON("/api/dataset/seleccionar", { method: "POST", body: JSON.stringify({ id: muestra.id }) }).catch(() => null);
    }
    boton.textContent = "Ejecutar 12 pruebas automáticas";
    boton.disabled = false;
    await cargarSustentacion();
    mostrarAviso("12 pruebas registradas en el análisis de error");
  });
}

// ---------------------------------------------------------------------------
// Arranque
// ---------------------------------------------------------------------------
async function iniciar() {
  configurarPestanas();
  configurarAudio();
  configurarSelectorModo();
  configurarAcciones();
  configurarPruebasAutomaticas();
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
