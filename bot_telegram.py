"""
bot_telegram.py - Asistente de Telegram de NutriVision IoT (@NutriVisionUTP_bot).

Base: el módulo de reportes que hizo el compañero (tabla de conservación,
recomendaciones e íconos). Esta versión lo convierte en un bot INTERACTIVO:

    1. RESPONDE comandos y botones (menú fijo abajo en el chat):
         📊 Estado      -> peso, gas, voltaje, conexión del ESP32 en vivo.
         🍎 Fruta       -> foto con la máscara de OpenCV + diagnóstico completo.
         🥗 Nutrición   -> calorías y azúcares frente a la dieta diaria.
         🎛 Control     -> tara / quitar tara, buzzer, LED, fruta aleatoria y modo (¡manda
                           comandos al ESP32 de Wokwi desde el celular!).
         ⏰ Recordatorios, 📈 Resumen, 🔔 Alertas, ❓ Ayuda.
    2. AVISA solo (notificaciones automáticas):
         - Reporte con foto cada vez que se analiza una fruta.
         - Alerta cuando una fruta pasa a PODRIDA (y la confirmación del ESP32).
         - Cuando el ESP32 de Wokwi se conecta o se desconecta.
    3. RECUERDA: crea un recordatorio de consumo según el estado de la fruta
       y permite crear recordatorios propios: /recordar 10 revisar el banano

¿Cómo recibe los mensajes? "Long polling": un hilo de fondo le pregunta a
Telegram (getUpdates) por mensajes nuevos y la petición queda abierta hasta
25 s esperando. Así no hace falta una URL pública (webhook) y funciona igual
en el portátil y en Render.

Seguridad: el bot SOLO obedece a los chats de TELEGRAM_CHAT_ID (pueden ser
varios separados por coma). A cualquier otro le responde con su chat id para
que el administrador lo pueda autorizar.

Los tiempos de conservación son ORIENTATIVOS (reglas del prototipo): no
determinan una fecha real de vencimiento ni certifican la inocuidad.
"""

import html
import itertools
import json
import os
import queue
import re
import threading
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

# ---------------------------------------------------------------------------
# 1. Configuración
# ---------------------------------------------------------------------------
URL_API_TELEGRAM = "https://api.telegram.org/bot{token}/{metodo}"
SEGUNDOS_ESPERA_LONG_POLLING = 25
SEGUNDOS_MAXIMOS_MENSAJE_VIEJO = 120   # al arrancar se ignoran órdenes viejas
SEGUNDOS_MINIMOS_ENTRE_REPORTES = 6    # anti-spam de reportes automáticos

MODOS_NOTIFICACION = {
    "todas": "Todas: cada fruta analizada, alertas y conexión del ESP32",
    "criticas": "Solo críticas: PODRIDA y alertas del ESP32",
    "silencio": "Silencio: el bot solo responde cuando le escribes",
}

# Demora de los recordatorios automáticos según el estado de la fruta.
# Modo DEMO (para la sustentación): minutos. Modo real: horas.
DEMORA_RECORDATORIO_DEMO_S = {"FRESCA": 5 * 60, "MADURA": 2 * 60, "PODRIDA": 60}
DEMORA_RECORDATORIO_REAL_S = {"FRESCA": 48 * 3600, "MADURA": 12 * 3600, "PODRIDA": 3600}

# Ingesta de referencia para poner la porción en contexto.
CALORIAS_DIARIAS_REFERENCIA = 2000      # dieta de referencia de etiquetado
AZUCAR_DIARIO_MAXIMO_OMS_G = 50         # OMS: < 10 % de la energía ≈ 50 g


def _leer_lista_chats():
    texto = os.getenv("TELEGRAM_CHAT_ID", "")
    return {parte.strip() for parte in texto.split(",") if parte.strip()}


# [OBJETIVO 4] [CRITERIO 4] Token y chat se leen de variables de entorno (.env / Render).
def configurado():
    """True si hay token y al menos un chat autorizado."""
    return bool(os.getenv("TELEGRAM_TOKEN", "").strip() and _leer_lista_chats())


# ---------------------------------------------------------------------------
# 2. Tablas del reporte (aporte del compañero)
# ---------------------------------------------------------------------------
TIEMPOS_CONSERVACION = {
    "Manzana": {"FRESCA": "3 a 5 días", "MADURA": "1 a 2 días", "PODRIDA": "no consumir"},
    "Banano": {"FRESCA": "3 a 4 días", "MADURA": "1 a 2 días", "PODRIDA": "no consumir"},
    "Naranja": {"FRESCA": "5 a 7 días", "MADURA": "2 a 3 días", "PODRIDA": "no consumir"},
}

RECOMENDACIONES = {
    "FRESCA": "Consérvala en un lugar fresco y ventilado. Puedes guardarla unos días más.",
    "MADURA": "Está en su mejor punto de sabor: lo ideal es consumirla pronto.",
    "PODRIDA": "Tiene moho o descomposición: descártala y sepárala de las demás frutas (el moho se propaga).",
}

TITULOS = {
    "FRESCA": "📋 REPORTE DE ANÁLISIS",
    "MADURA": "⚠️ AVISO PREVENTIVO",
    "PODRIDA": "🚫 FRUTA PODRIDA · NO APTA PARA EL CONSUMO",
}

ICONOS_FRUTA = {"Manzana": "🍎", "Banano": "🍌", "Naranja": "🍊"}
APTITUD_CONSUMO = {
    "FRESCA": "✅ Apta para el consumo",
    "MADURA": "✅ Apta: consumir pronto",
    "PODRIDA": "⛔ <b>NO APTA PARA EL CONSUMO</b>",
}

ICONOS_ESTADO = {"FRESCA": "🟢", "MADURA": "🟡", "PODRIDA": "🔴", "ESPERA": "⚪", "TARA APLICADA": "⚪"}

# Botones del menú fijo -> comando que ejecutan.
BOTONES_MENU = {
    "📊 Estado": "/estado", "🍎 Fruta": "/fruta",
    "🥗 Nutrición": "/nutricion", "🎛 Control": "/control",
    "⏰ Recordatorios": "/recordatorios", "📈 Resumen": "/resumen",
    "🔔 Alertas": "/alertas", "❓ Ayuda": "/ayuda",
}
TECLADO_MENU = {
    "keyboard": [
        ["📊 Estado", "🍎 Fruta"], ["🥗 Nutrición", "🎛 Control"],
        ["⏰ Recordatorios", "📈 Resumen"], ["🔔 Alertas", "❓ Ayuda"],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}

LISTA_COMANDOS = [
    ("estado", "📊 Lecturas en vivo de la báscula"),
    ("fruta", "🍎 Última fruta analizada (con foto)"),
    ("nutricion", "🥗 Calorías y azúcares de la porción"),
    ("control", "🎛 Controlar el ESP32 de Wokwi"),
    ("recordatorios", "⏰ Ver y cancelar recordatorios"),
    ("recordar", "⏰ /recordar 10 revisar el banano"),
    ("resumen", "📈 Resumen de pruebas y del modelo"),
    ("alertas", "🔔 Elegir qué notificaciones recibir"),
    ("ayuda", "❓ Qué puede hacer el bot"),
]

# ---------------------------------------------------------------------------
# 3. Estado interno del bot
# ---------------------------------------------------------------------------
_acciones = {}                         # funciones de app.py (ver iniciar_bot)
_sesion_http = requests.Session()
_cola_notificaciones = queue.Queue()  # envíos automáticos, en su propio hilo
_candado = threading.Lock()
_recordatorios = []                    # [{id, chat_id, texto, vence, automatico}]
_contador_recordatorios = itertools.count(1)
_estado_bot = {
    "iniciado": False,
    "escuchando": False,
    "usuario_bot": None,
    "modo_notificacion": os.getenv("TELEGRAM_NOTIFICACIONES", "todas"),
    "ultimo_envio": None,
    "ultimo_error": None,
    "mensajes_enviados": 0,
    "ultimo_reporte_automatico": 0.0,
}


def recordatorios_demo():
    return os.getenv("TELEGRAM_RECORDATORIOS_DEMO", "1") == "1"


def estado_bot():
    """Resumen del bot para la página web."""
    with _candado:
        pendientes = len(_recordatorios)
    return {
        "configurado": configurado(),
        "escuchando": _estado_bot["escuchando"],
        "usuario_bot": _estado_bot["usuario_bot"],
        "modo_notificacion": _estado_bot["modo_notificacion"],
        "mensajes_enviados": _estado_bot["mensajes_enviados"],
        "ultimo_envio": _estado_bot["ultimo_envio"],
        "ultimo_error": _estado_bot["ultimo_error"],
        "recordatorios_pendientes": pendientes,
        "chats_autorizados": len(_leer_lista_chats()),
    }


# ---------------------------------------------------------------------------
# 4. Comunicación con la API de Telegram
# ---------------------------------------------------------------------------

def _llamar_api(metodo, datos=None, archivos=None, tiempo_espera=15):
    """Llama un método de la API de Telegram y devuelve 'result' (o None)."""
    url = URL_API_TELEGRAM.format(token=os.getenv("TELEGRAM_TOKEN", "").strip(), metodo=metodo)
    try:
        if archivos:
            respuesta = _sesion_http.post(url, data=datos, files=archivos, timeout=tiempo_espera)
        else:
            respuesta = _sesion_http.post(url, json=datos or {}, timeout=tiempo_espera)
        cuerpo = respuesta.json()
    except (requests.RequestException, ValueError) as error:
        _estado_bot["ultimo_error"] = f"{metodo}: sin conexión ({error.__class__.__name__})"
        return None
    if not cuerpo.get("ok"):
        _estado_bot["ultimo_error"] = f"{metodo}: {cuerpo.get('description', 'error')}"
        if cuerpo.get("error_code") == 409:
            raise ConflictoDeInstancias(cuerpo.get("description", ""))
        return None
    return cuerpo.get("result")


class ConflictoDeInstancias(Exception):
    """Otra copia del servidor (p. ej. Render) ya está leyendo los mensajes del bot."""


def _registrar_envio(resultado):
    if resultado is not None:
        _estado_bot["mensajes_enviados"] += 1
        _estado_bot["ultimo_envio"] = time.strftime("%H:%M:%S")
    return resultado is not None


def enviar_texto(chat_id, texto, botones=None, teclado=None):
    """Envía un mensaje con formato HTML. botones = teclado en línea (inline)."""
    datos = {"chat_id": chat_id, "text": texto, "parse_mode": "HTML", "disable_web_page_preview": True}
    if botones:
        datos["reply_markup"] = {"inline_keyboard": botones}
    elif teclado:
        datos["reply_markup"] = teclado
    return _registrar_envio(_llamar_api("sendMessage", datos))


def enviar_foto(chat_id, imagen_png, leyenda, botones=None):
    """Envía una foto (bytes PNG) con su leyenda. Si falla, envía solo el texto."""
    datos = {"chat_id": chat_id, "caption": leyenda[:1024], "parse_mode": "HTML"}
    if botones:
        datos["reply_markup"] = json.dumps({"inline_keyboard": botones})
    resultado = _llamar_api("sendPhoto", datos, archivos={"photo": ("analisis.png", imagen_png, "image/png")},
                            tiempo_espera=30)
    if resultado is None:
        return enviar_texto(chat_id, leyenda, botones)
    return _registrar_envio(resultado)


def _editar_texto(chat_id, id_mensaje, texto, botones=None):
    datos = {"chat_id": chat_id, "message_id": id_mensaje, "text": texto, "parse_mode": "HTML"}
    if botones:
        datos["reply_markup"] = {"inline_keyboard": botones}
    _llamar_api("editMessageText", datos)


def _responder_boton(id_consulta, texto=""):
    """Muestra un mensajito emergente arriba del chat al pulsar un botón."""
    _llamar_api("answerCallbackQuery", {"callback_query_id": id_consulta, "text": texto[:190]})


# ---------------------------------------------------------------------------
# 5. Formato de los mensajes
# ---------------------------------------------------------------------------

def _barra(valor, maximo, segmentos=10):
    """Barra de progreso con caracteres: ▰▰▰▱▱▱▱▱▱▱"""
    llenos = max(0, min(segmentos, round(segmentos * valor / maximo))) if maximo else 0
    return "▰" * llenos + "▱" * (segmentos - llenos)


def _e(texto):
    """Escapa texto para el modo HTML de Telegram (evita que < o & rompan el mensaje)."""
    return html.escape(str(texto), quote=False)


def formatear_reporte(reporte, titulo=None):
    """Mensaje completo de una fruta analizada (se usa como leyenda de la foto)."""
    fruta, estado = reporte["fruta"], reporte["estado"]
    tiempo = TIEMPOS_CONSERVACION.get(fruta, {}).get(estado, "no disponible")
    titulo = titulo or TITULOS.get(estado, "📋 REPORTE DE ANÁLISIS")
    lineas = [
        f"🌿 <b>NutriVision IoT</b> · {titulo}",
        "",
        f"{ICONOS_FRUTA.get(fruta, '🍏')} <b>{_e(fruta)}</b> · {reporte['peso']:.1f} g",
        f"{ICONOS_ESTADO.get(estado, '⚪')} Estado: <b>{_e(estado)}</b>",
        f"🧠 Red neuronal: {reporte['confianza']:.1f} % de confianza",
        f"🔍 Manchas: {reporte['manchas']:.1f} % · 🦠 Moho: {reporte.get('moho', 0):.1f} %",
        f"💨 Gas MQ-135: {reporte['gas_adc']} ADC ({reporte['voltaje']:.2f} V)",
    ]
    if reporte.get("fruta_real"):
        acierto = "✅" if reporte["fruta_real"] == fruta else "❌"
        lineas.append(f"🏷 Etiqueta del dataset: {_e(reporte['fruta_real'])} {_e(reporte['estado_real'])} {acierto}")
    lineas += [
        "",
        APTITUD_CONSUMO.get(estado, ""),
        f"🔥 {reporte['calorias']:.1f} kcal · 🍬 {reporte['azucares']:.1f} g de azúcar",
        (f"⏳ Consumir en: <b>{_e(tiempo)}</b> (orientativo)" if estado != "PODRIDA"
         else "🗑 Descartar: no la consumas."),
        f"💡 {_e(RECOMENDACIONES.get(estado, 'Se requiere una revisión adicional.'))}",
        "",
        f"<i>📡 {_e(_nombre_fuente(reporte['modo']))} · prototipo académico UTP</i>",
    ]
    return "\n".join(lineas)


def _nombre_fuente(modo):
    return "ESP32 en Wokwi (sensores reales simulados)" if modo == "WOKWI" else "Laboratorio virtual 3D"


def formatear_estado(estado):
    """Mensaje de /estado: lecturas en vivo de la báscula."""
    lectura = estado["lectura"]
    if estado["modo"] == "WOKWI":
        modo = "🛰 IoT en vivo (Wokwi)"
    else:
        modo = "🧪 Laboratorio virtual 3D"
    if estado["esp32_conectado"]:
        conexion = f"🟢 conectado por {estado['canal_esp32']} (hace {estado['segundos_sync']:.1f} s)"
    else:
        conexion = "🔴 desconectado"
    diagnostico = estado["estado"]
    lineas = [
        "📊 <b>Estado de la báscula</b>",
        "",
        f"Modo: {modo}",
        f"ESP32: {conexion}",
        "",
        f"⚖️ Peso: <b>{lectura['peso_gramos']:.1f} g</b>",
        f"💨 Gas: <b>{lectura['gas_adc']}</b> ADC  {_barra(lectura['gas_adc'], 4095)}",
        f"⚡ Voltaje MQ-135: {lectura['voltaje_adc']:.3f} V",
        f"🚦 Estado: {ICONOS_ESTADO.get(diagnostico, '⚪')} <b>{_e(diagnostico)}</b>",
    ]
    if estado.get("fruta"):
        lineas.append(f"{ICONOS_FRUTA.get(estado['fruta'], '🍏')} Fruta en el plato: {_e(estado['fruta'])}")
    lineas.append(f"\n<i>Actualizado {time.strftime('%H:%M:%S')}</i>")
    return "\n".join(lineas)


def formatear_nutricion(reporte):
    """Calorías y azúcares en contexto de la dieta diaria."""
    porcentaje_calorias = 100 * reporte["calorias"] / CALORIAS_DIARIAS_REFERENCIA
    porcentaje_azucar = 100 * reporte["azucares"] / AZUCAR_DIARIO_MAXIMO_OMS_G
    if reporte["estado"] == "PODRIDA":
        return (f"⛔ <b>Tu {_e(reporte['fruta'].lower())} está PODRIDA: no apta para el consumo.</b>\n\n"
                "No tiene sentido calcular su aporte nutricional: descártala.")
    return "\n".join([
        f"🥗 <b>Nutrición de tu {_e(reporte['fruta'].lower())}</b> ({reporte['peso']:.1f} g)",
        "",
        f"🔥 Energía: <b>{reporte['calorias']:.1f} kcal</b>",
        f"   {_barra(porcentaje_calorias, 100)} {porcentaje_calorias:.1f} % de {CALORIAS_DIARIAS_REFERENCIA} kcal/día",
        f"🍬 Azúcares: <b>{reporte['azucares']:.1f} g</b>",
        f"   {_barra(porcentaje_azucar, 100)} {porcentaje_azucar:.1f} % del máximo OMS ({AZUCAR_DIARIO_MAXIMO_OMS_G} g/día)",
        "",
        "📐 cantidad = (peso / 100 g) × valor por 100 g (USDA FoodData Central)",
        "<i>Estimación de la porción, no un análisis químico.</i>",
    ])


# ---------------------------------------------------------------------------
# 6. Botones en línea (inline)
# ---------------------------------------------------------------------------
BOTONES_CONTROL = [
    [{"text": "⚖️ Tara remota", "callback_data": "cmd:tara"}, {"text": "↩️ Quitar tara", "callback_data": "cmd:quitar_tara"}],
    [{"text": "🔊 Probar buzzer", "callback_data": "cmd:buzzer"}, {"text": "💡 Probar LED", "callback_data": "cmd:probar_led"}],
    [{"text": "🔁 Reiniciar alerta", "callback_data": "cmd:reiniciar_alerta"}],
    [{"text": "🎲 Colocar fruta aleatoria del dataset", "callback_data": "acc:fruta_aleatoria"}],
    [{"text": "🛰 Modo Wokwi", "callback_data": "modo:WOKWI"}, {"text": "🧪 Modo Laboratorio", "callback_data": "modo:LABORATORIO"}],
]
BOTONES_ESTADO = [[
    {"text": "🔄 Actualizar", "callback_data": "ver:estado"},
    {"text": "🍎 Ver fruta", "callback_data": "ver:fruta"},
    {"text": "🎛 Control", "callback_data": "ver:control"},
]]
BOTONES_REPORTE = [[
    {"text": "🥗 Nutrición", "callback_data": "ver:nutricion"},
    {"text": "📊 Estado en vivo", "callback_data": "ver:estado"},
    {"text": "🎲 Otra fruta", "callback_data": "acc:fruta_aleatoria"},
]]


# ---------------------------------------------------------------------------
# 7. Recordatorios
# ---------------------------------------------------------------------------

def _describir_demora(segundos):
    if segundos < 60:
        return f"{int(segundos)} s"
    if segundos < 3600:
        return f"{segundos / 60:.0f} min"
    return f"{segundos / 3600:.0f} h"


def crear_recordatorio(chat_id, texto, segundos, automatico=False):
    """Programa un mensaje para dentro de `segundos`. Devuelve su id."""
    with _candado:
        if automatico:
            # Solo un recordatorio automático por chat: el de la fruta más reciente.
            _recordatorios[:] = [r for r in _recordatorios if not (r["automatico"] and r["chat_id"] == chat_id)]
        identificador = next(_contador_recordatorios)
        _recordatorios.append({
            "id": identificador, "chat_id": chat_id, "texto": texto,
            "vence": time.time() + segundos, "automatico": automatico,
        })
    return identificador


def _cancelar_recordatorio(chat_id, identificador):
    with _candado:
        antes = len(_recordatorios)
        _recordatorios[:] = [r for r in _recordatorios if not (r["id"] == identificador and r["chat_id"] == chat_id)]
        return len(_recordatorios) < antes


def _hilo_recordatorios():
    """Revisa cada segundo si algún recordatorio ya venció y lo envía."""
    while True:
        time.sleep(1)
        ahora = time.time()
        with _candado:
            vencidos = [r for r in _recordatorios if r["vence"] <= ahora]
            _recordatorios[:] = [r for r in _recordatorios if r["vence"] > ahora]
        for recordatorio in vencidos:
            enviar_texto(recordatorio["chat_id"], f"⏰ <b>Recordatorio</b>\n\n{recordatorio['texto']}")


def _programar_recordatorio_de_fruta(reporte):
    """Recordatorio automático según el estado de la fruta reportada."""
    fruta, estado = reporte["fruta"], reporte["estado"]
    demoras = DEMORA_RECORDATORIO_DEMO_S if recordatorios_demo() else DEMORA_RECORDATORIO_REAL_S
    demora = demoras.get(estado)
    if demora is None:
        return None
    icono = ICONOS_FRUTA.get(fruta, "🍏")
    textos = {
        "FRESCA": f"{icono} Hace un rato tu <b>{_e(fruta.lower())}</b> estaba FRESCA. "
                  f"Vuelve a ponerla en la báscula para seguir su maduración.",
        "MADURA": f"{icono} ¡No la olvides! Tu <b>{_e(fruta.lower())}</b> estaba MADURA: "
                  f"está en su mejor punto, cómela hoy.",
        "PODRIDA": f"{icono} ¿Ya descartaste tu <b>{_e(fruta.lower())}</b> PODRIDA? "
                   f"No es apta para el consumo. Revisa también las frutas que estaban junto a ella.",
    }
    for chat_id in _leer_lista_chats():
        crear_recordatorio(chat_id, textos[estado], demora, automatico=True)
    return demora


def _interpretar_duracion(texto):
    """'10' -> 600 s · '30s' -> 30 · '5m' -> 300 · '2h' -> 7200. None si no se entiende."""
    coincidencia = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(s|seg|m|min|h|hora|horas)?", texto.strip().lower())
    if not coincidencia:
        return None
    valor = float(coincidencia.group(1).replace(",", "."))
    unidad = coincidencia.group(2) or "m"
    multiplicador = {"s": 1, "seg": 1, "m": 60, "min": 60, "h": 3600, "hora": 3600, "horas": 3600}[unidad]
    segundos = valor * multiplicador
    return segundos if 5 <= segundos <= 7 * 24 * 3600 else None


# ---------------------------------------------------------------------------
# 8. Notificaciones automáticas (las llama app.py; se envían en otro hilo)
# ---------------------------------------------------------------------------

def _debe_notificar(nivel):
    """nivel: 'normal' (todo) o 'critico' (PODRIDA / alertas)."""
    modo = _estado_bot["modo_notificacion"]
    if modo == "silencio" or not configurado():
        return False
    return modo == "todas" or nivel == "critico"


def _encolar(funcion, *argumentos):
    _cola_notificaciones.put((funcion, argumentos))


def _hilo_notificaciones():
    """Envía en orden las notificaciones automáticas sin bloquear a Flask."""
    while True:
        funcion, argumentos = _cola_notificaciones.get()
        try:
            funcion(*argumentos)
        except Exception as error:
            _estado_bot["ultimo_error"] = f"notificación: {error!r}"


def notificar_reporte(reporte, imagen_png=None):
    """Reporte automático de una fruta (con foto si hay). True si se encoló."""
    nivel = "critico" if reporte["estado"] == "PODRIDA" else "normal"
    if not _debe_notificar(nivel):
        return False
    ahora = time.time()
    if nivel == "normal" and ahora - _estado_bot["ultimo_reporte_automatico"] < SEGUNDOS_MINIMOS_ENTRE_REPORTES:
        return False
    _estado_bot["ultimo_reporte_automatico"] = ahora
    _encolar(_enviar_reporte_a_todos, reporte, imagen_png, None)
    return True


def _enviar_reporte_a_todos(reporte, imagen_png, titulo):
    demora = _programar_recordatorio_de_fruta(reporte)
    leyenda = formatear_reporte(reporte, titulo)
    if demora:
        leyenda += f"\n⏰ Te lo recordaré en {_describir_demora(demora)}."
    enviado = False
    for chat_id in _leer_lista_chats():
        if imagen_png:
            enviado = enviar_foto(chat_id, imagen_png, leyenda, BOTONES_REPORTE) or enviado
        else:
            enviado = enviar_texto(chat_id, leyenda, BOTONES_REPORTE) or enviado
    print(f"[TELEGRAM] Reporte {reporte['fruta']} {reporte['estado']}: {'enviado' if enviado else 'falló'}")
    return enviado


def enviar_reporte_manual(reporte, imagen_png=None):
    """Botón 'Enviar reporte a Telegram' de la web: envía YA (síncrono)."""
    if not configurado():
        return False
    return _enviar_reporte_a_todos(reporte, imagen_png, "📤 REPORTE ENVIADO DESDE LA WEB")


def notificar_conexion_esp32(conectado, canal):
    if not _debe_notificar("normal"):
        return
    if conectado:
        texto = (f"🟢 <b>ESP32 conectado</b> por {_e(canal)}.\n"
                 "La báscula de Wokwi está en línea: ya puedes usar 🎛 Control.")
    else:
        texto = "🔴 <b>ESP32 desconectado.</b>\nLa simulación de Wokwi se detuvo o perdió la red."
    for chat_id in _leer_lista_chats():
        _encolar(enviar_texto, chat_id, texto)


# [OBJETIVO 4] Alerta automática cuando el ESP32 detecta una fruta PODRIDA.
def notificar_alerta_esp32(datos):
    """El ESP32 confirma que activó su alarma local (LED rojo + buzzer)."""
    if not _debe_notificar("critico"):
        return
    texto = (
        "📟 <b>Alarma activada en la báscula (ESP32)</b>\n"
        f"{ICONOS_FRUTA.get(datos.get('fruta'), '🍏')} {_e(datos.get('fruta', '—'))} · "
        f"{float(datos.get('peso_gramos', 0)):.1f} g · gas {datos.get('gas_adc', '—')} ADC\n"
        "LED rojo y buzzer encendidos. Usa 🎛 Control → 🔁 Reiniciar alerta cuando la retires."
    )
    for chat_id in _leer_lista_chats():
        _encolar(enviar_texto, chat_id, texto)


# ---------------------------------------------------------------------------
# 9. Respuestas a comandos y botones
# ---------------------------------------------------------------------------

def _texto_ayuda():
    return "\n".join([
        "🌿 <b>NutriVision IoT</b> · asistente de la báscula inteligente",
        "",
        "Uso la cámara (visión artificial + red neuronal), la báscula HX711 y el sensor de gas "
        "MQ-135 del ESP32 para decirte qué fruta es, en qué estado está y cuánto aporta.",
        "",
        "<b>Comandos</b>",
        *[f"/{nombre} — {descripcion}" for nombre, descripcion in LISTA_COMANDOS],
        "",
        "<b>Te aviso automáticamente</b> cuando se analiza una fruta, si pasa a PODRIDA "
        "y cuando el ESP32 de Wokwi se conecta o desconecta. Cámbialo en 🔔 Alertas.",
        "",
        "Ejemplos: <code>/recordar 10 revisar el banano</code> · <code>/recordar 2h comprar naranjas</code>",
    ])


def _responder_estado(chat_id, id_mensaje=None):
    texto = formatear_estado(_acciones["obtener_estado"]())
    if id_mensaje:
        _editar_texto(chat_id, id_mensaje, texto, BOTONES_ESTADO)
    else:
        enviar_texto(chat_id, texto, BOTONES_ESTADO)


def _responder_fruta(chat_id):
    reporte = _acciones["obtener_reporte"]()
    if not reporte:
        enviar_texto(chat_id, "🍽 Aún no hay una fruta con peso sobre la báscula.\n"
                              "Pon una en la web o pulsa el botón:",
                     [[{"text": "🎲 Colocar fruta aleatoria", "callback_data": "acc:fruta_aleatoria"}]])
        return
    imagen = _acciones["obtener_imagen"]()
    leyenda = formatear_reporte(reporte)
    if imagen:
        enviar_foto(chat_id, imagen, leyenda, BOTONES_REPORTE)
    else:
        enviar_texto(chat_id, leyenda, BOTONES_REPORTE)


def _responder_nutricion(chat_id):
    reporte = _acciones["obtener_reporte"]()
    if not reporte:
        enviar_texto(chat_id, "🥗 Coloca una fruta en la báscula para calcular su aporte nutricional.")
        return
    enviar_texto(chat_id, formatear_nutricion(reporte))


def _responder_recordatorios(chat_id):
    with _candado:
        propios = sorted((r for r in _recordatorios if r["chat_id"] == chat_id), key=lambda r: r["vence"])
    if not propios:
        enviar_texto(chat_id, "⏰ No tienes recordatorios pendientes.\n\n"
                              "Crea uno: <code>/recordar 10 revisar el banano</code>\n"
                              "(número = minutos; también 30s, 2h)")
        return
    lineas = ["⏰ <b>Recordatorios pendientes</b>", ""]
    botones = []
    for recordatorio in propios:
        faltan = _describir_demora(max(0, recordatorio["vence"] - time.time()))
        tipo = "🤖" if recordatorio["automatico"] else "✍️"
        resumen = re.sub(r"<[^>]+>", "", recordatorio["texto"])[:60]
        lineas.append(f"{tipo} #{recordatorio['id']} · en {faltan}: {_e(resumen)}")
        botones.append([{"text": f"❌ Cancelar #{recordatorio['id']}", "callback_data": f"rec:cancelar:{recordatorio['id']}"}])
    enviar_texto(chat_id, "\n".join(lineas), botones)


def _responder_recordar(chat_id, argumentos):
    partes = argumentos.split(maxsplit=1)
    segundos = _interpretar_duracion(partes[0]) if partes else None
    if segundos is None or len(partes) < 2:
        enviar_texto(chat_id, "✍️ Uso: <code>/recordar 10 revisar el banano</code>\n"
                              "Tiempo: número de minutos, o con unidad: 30s, 5m, 2h (máx. 7 días).")
        return
    identificador = crear_recordatorio(chat_id, f"✍️ {_e(partes[1])}", segundos)
    enviar_texto(chat_id, f"✅ Listo. Te lo recuerdo en <b>{_describir_demora(segundos)}</b> (#{identificador}).")


def _responder_resumen(chat_id):
    resumen = _acciones["obtener_resumen"]()
    modelo, pruebas = resumen["modelo"], resumen["pruebas"]
    lineas = [
        "📈 <b>Resumen de NutriVision</b>",
        "",
        "<b>Red neuronal</b>",
        f"🧠 {_e(modelo['nombre'])}",
        f"🎯 Exactitud de fruta: <b>{modelo['exactitud'] * 100:.1f} %</b> en {modelo['fotos_prueba']} fotos no vistas",
        f"📚 Entrenada con {modelo['fotos_entrenamiento']} ejemplos · {modelo['entradas']} características",
        "",
        "<b>Pruebas de esta sesión</b>",
    ]
    if pruebas["total_pruebas"]:
        lineas += [
            f"🧪 Pruebas: {pruebas['total_pruebas']}",
            f"🍎 Acierto de fruta: {pruebas['exactitud_fruta'] * 100:.1f} %",
            f"🚦 Acierto de estado: {pruebas['exactitud_estado'] * 100:.1f} %",
            f"⚖️ Error medio de peso: {pruebas['error_medio_absoluto_peso_g']:.2f} g",
        ]
    else:
        lineas.append("Aún no hay pruebas. Usa 🎲 en 🎛 Control para hacer una.")
    enviar_texto(chat_id, "\n".join(lineas))


def _botones_alertas():
    actual = _estado_bot["modo_notificacion"]
    return [[{"text": ("✅ " if clave == actual else "") + descripcion.split(":")[0], "callback_data": f"notif:{clave}"}]
            for clave, descripcion in MODOS_NOTIFICACION.items()]


def _responder_alertas(chat_id, id_mensaje=None):
    actual = _estado_bot["modo_notificacion"]
    texto = ("🔔 <b>Notificaciones automáticas</b>\n\n"
             f"Ahora: <b>{_e(MODOS_NOTIFICACION.get(actual, actual))}</b>\n\nElige una opción:")
    if id_mensaje:
        _editar_texto(chat_id, id_mensaje, texto, _botones_alertas())
    else:
        enviar_texto(chat_id, texto, _botones_alertas())


# [OBJETIVO 4] Comandos del chat (/estado, /fruta, control remoto del ESP32...).
def _procesar_comando(chat_id, texto, nombre_usuario):
    texto = BOTONES_MENU.get(texto, texto)
    if not texto.startswith("/"):
        enviar_texto(chat_id, "🤔 No entendí. Usa los botones del menú o /ayuda.", teclado=TECLADO_MENU)
        return
    comando, _, argumentos = texto.partition(" ")
    comando = comando.split("@")[0].lower()   # /estado@NutriVisionUTP_bot -> /estado

    if comando in ("/start", "/menu"):
        saludo = f"👋 ¡Hola, {_e(nombre_usuario)}!\n\n" + _texto_ayuda()
        enviar_texto(chat_id, saludo, teclado=TECLADO_MENU)
    elif comando == "/ayuda":
        enviar_texto(chat_id, _texto_ayuda(), teclado=TECLADO_MENU)
    elif comando == "/estado":
        _responder_estado(chat_id)
    elif comando == "/fruta":
        _responder_fruta(chat_id)
    elif comando == "/nutricion":
        _responder_nutricion(chat_id)
    elif comando == "/control":
        enviar_texto(chat_id, "🎛 <b>Control remoto</b>\nLos comandos llegan al ESP32 de Wokwi en tiempo real "
                              "(en Modo Laboratorio se aplican al gemelo 3D).", BOTONES_CONTROL)
    elif comando == "/recordatorios":
        _responder_recordatorios(chat_id)
    elif comando == "/recordar":
        _responder_recordar(chat_id, argumentos)
    elif comando == "/resumen":
        _responder_resumen(chat_id)
    elif comando == "/alertas":
        _responder_alertas(chat_id)
    elif comando == "/id":
        enviar_texto(chat_id, f"🆔 Tu chat id es <code>{chat_id}</code>")
    else:
        enviar_texto(chat_id, "🤔 Comando desconocido. Mira /ayuda.")


def _procesar_boton(consulta):
    """Botones en línea: callback_data = 'tipo:valor'."""
    chat_id = str(consulta["message"]["chat"]["id"])
    id_mensaje = consulta["message"]["message_id"]
    tipo, _, valor = consulta.get("data", "").partition(":")

    if tipo == "cmd":
        exito, descripcion = _acciones["ejecutar_comando"](valor)
        _responder_boton(consulta["id"], ("✅ " if exito else "⚠️ ") + descripcion)
    elif tipo == "acc" and valor == "fruta_aleatoria":
        _responder_boton(consulta["id"], "🎲 Analizando una fruta del dataset…")
        try:
            _acciones["colocar_fruta_aleatoria"]()
        except Exception as error:
            enviar_texto(chat_id, f"⚠️ No se pudo colocar la fruta: {_e(error)}")
            return
        time.sleep(0.3)  # deja que llegue la primera lectura de peso
        _responder_fruta(chat_id)
    elif tipo == "modo":
        _acciones["cambiar_modo"](valor)
        nombre = "IoT en vivo (Wokwi)" if valor == "WOKWI" else "Laboratorio virtual 3D"
        _responder_boton(consulta["id"], f"Modo {nombre} activado")
    elif tipo == "ver":
        _responder_boton(consulta["id"])
        if valor == "estado":
            _responder_estado(chat_id, id_mensaje if consulta["message"].get("text") else None)
        elif valor == "fruta":
            _responder_fruta(chat_id)
        elif valor == "nutricion":
            _responder_nutricion(chat_id)
        elif valor == "control":
            enviar_texto(chat_id, "🎛 <b>Control remoto</b>", BOTONES_CONTROL)
    elif tipo == "rec":
        identificador = int(valor.split(":")[-1])
        cancelado = _cancelar_recordatorio(chat_id, identificador)
        _responder_boton(consulta["id"], "Recordatorio cancelado" if cancelado else "Ya no existe")
    elif tipo == "notif" and valor in MODOS_NOTIFICACION:
        _estado_bot["modo_notificacion"] = valor
        _responder_boton(consulta["id"], MODOS_NOTIFICACION[valor])
        _responder_alertas(chat_id, id_mensaje)
    else:
        _responder_boton(consulta["id"])


def _procesar_actualizacion(actualizacion):
    """Un 'update' de Telegram: mensaje de texto o pulsación de botón."""
    if "callback_query" in actualizacion:
        consulta = actualizacion["callback_query"]
        if str(consulta["message"]["chat"]["id"]) not in _leer_lista_chats():
            _responder_boton(consulta["id"], "🔒 Bot privado")
            return
        _procesar_boton(consulta)
        return

    mensaje = actualizacion.get("message")
    if not mensaje or "text" not in mensaje:
        return
    chat_id = str(mensaje["chat"]["id"])
    if time.time() - mensaje.get("date", 0) > SEGUNDOS_MAXIMOS_MENSAJE_VIEJO:
        return  # orden vieja (se envió con el servidor apagado): se ignora
    if chat_id not in _leer_lista_chats():
        enviar_texto(chat_id, "🔒 Este bot es privado del proyecto NutriVision IoT (UTP).\n"
                              f"Tu chat id es <code>{chat_id}</code>: pídele al administrador "
                              "que lo agregue a TELEGRAM_CHAT_ID.")
        print(f"[TELEGRAM] Mensaje de un chat no autorizado: {chat_id}")
        return
    nombre = mensaje.get("from", {}).get("first_name", "")
    _procesar_comando(chat_id, mensaje["text"].strip(), nombre)


def _hilo_escucha():
    """Long polling: pide mensajes nuevos a Telegram en un ciclo infinito."""
    desplazamiento = None
    while True:
        try:
            actualizaciones = _llamar_api(
                "getUpdates",
                {"timeout": SEGUNDOS_ESPERA_LONG_POLLING, "offset": desplazamiento,
                 "allowed_updates": ["message", "callback_query"]},
                tiempo_espera=SEGUNDOS_ESPERA_LONG_POLLING + 10,
            )
        except ConflictoDeInstancias:
            _estado_bot["escuchando"] = False
            print("[TELEGRAM] Otra copia del servidor está escuchando al bot (¿Render y local a la vez?). "
                  "Reintento en 30 s. Pon TELEGRAM_ESCUCHAR=0 en una de las dos.")
            time.sleep(30)
            continue
        if actualizaciones is None:
            _estado_bot["escuchando"] = False
            time.sleep(5)  # sin internet: espera y reintenta
            continue
        _estado_bot["escuchando"] = True
        for actualizacion in actualizaciones:
            desplazamiento = actualizacion["update_id"] + 1  # "ya leí hasta aquí"
            try:
                _procesar_actualizacion(actualizacion)
            except Exception as error:  # un mensaje raro nunca debe tumbar el bot
                print(f"[TELEGRAM] Error procesando un mensaje: {error!r}")


# ---------------------------------------------------------------------------
# 10. Arranque
# ---------------------------------------------------------------------------

# [OBJETIVO 4] Arranque del bot (long polling en un hilo de fondo).
def iniciar_bot(acciones):
    """
    Arranca los hilos del bot. `acciones` son funciones de app.py:
        obtener_estado()            -> dict con modo, lectura, conexión del ESP32
        obtener_reporte()           -> dict de la fruta actual (o None)
        obtener_imagen()            -> bytes PNG de la máscara (o None)
        obtener_resumen()           -> métricas del modelo y de las pruebas
        ejecutar_comando(comando)   -> (éxito, descripción)
        colocar_fruta_aleatoria()   -> analiza una muestra del dataset
        cambiar_modo(modo)
    """
    # Por PID (no True/False): si el proceso es una copia (fork), los hilos
    # del bot no existen en ella y se deben arrancar de nuevo.
    if _estado_bot.get("pid") == os.getpid():
        return
    _estado_bot["pid"] = os.getpid()
    _estado_bot["iniciado"] = True
    _acciones.update(acciones)
    if not configurado():
        print("[TELEGRAM] Sin TELEGRAM_TOKEN / TELEGRAM_CHAT_ID: bot desactivado.")
        return

    threading.Thread(target=_hilo_notificaciones, name="telegram-envios", daemon=True).start()
    threading.Thread(target=_hilo_recordatorios, name="telegram-recordatorios", daemon=True).start()

    def preparar_y_escuchar():
        perfil = _llamar_api("getMe")
        if perfil:
            _estado_bot["usuario_bot"] = perfil.get("username")
            print(f"[TELEGRAM] Bot @{perfil.get('username')} listo · notificaciones: {_estado_bot['modo_notificacion']}")
        _llamar_api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in LISTA_COMANDOS]})
        if os.getenv("TELEGRAM_ESCUCHAR", "1") == "1":
            _hilo_escucha()

    threading.Thread(target=preparar_y_escuchar, name="telegram-escucha", daemon=True).start()
