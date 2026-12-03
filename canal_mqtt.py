"""
canal_mqtt.py - Canal en TIEMPO REAL entre el ESP32 (Wokwi), el servidor y la web.

¿Por qué MQTT y no solo HTTP?
    Con HTTP el ESP32 PREGUNTA cada 2 s ("¿hay algo nuevo?") y cada pregunta a
    Render abre una conexión segura que tarda ~1 s. Un comando de la web podía
    tardar hasta 3 s en llegar y el ESP32 quedaba bloqueado esperando.

    MQTT funciona como un grupo de chat con "temas" (topics):
      - Cualquiera PUBLICA un mensaje en un tema.
      - El broker (servidor intermediario) lo REENVÍA al instante a todos los
        que están SUSCRITOS a ese tema.
    La conexión queda abierta todo el tiempo, así que no hay que preguntar:
    los mensajes llegan en ~100-300 ms. Es el estándar del IoT.

Temas que usa NutriVision (todos empiezan por PREFIJO_MQTT):
    .../telemetria  ESP32 -> todos     peso, gas, voltaje y estado (varias veces/s)
    .../vision      servidor -> ESP32  fruta, % de manchas y % de moho (mensaje RETENIDO:
                                       el broker lo guarda y se lo entrega al
                                       ESP32 apenas se conecta)
    .../comandos    web/servidor -> ESP32  tara, buzzer, probar_led, reiniciar_alerta
    .../alertas     ESP32 -> servidor  evento PODRIDA (el bot lo envía a Telegram)
    .../presencia   ESP32 -> todos     "online"/"offline" (RETENIDO). Si el ESP32
                                       se cae, el broker publica "offline" por él
                                       (mensaje de "última voluntad", LWT).

El navegador se conecta al MISMO broker por WebSocket seguro (wss), por eso
la página ve la telemetría del ESP32 sin esperar al servidor.

El endpoint HTTP /api/esp32/sincronizar sigue existiendo como RESPALDO: si
el broker no responde, el ESP32 vuelve a sincronizar por HTTP.
"""

import json
import os
import threading
import time
import uuid

try:
    import paho.mqtt.client as mqtt
except ImportError:  # el sistema sigue funcionando solo con HTTP
    mqtt = None

try:
    import certifi
except ImportError:
    certifi = None

# ---------------------------------------------------------------------------
# Configuración (puede cambiarse con variables de entorno en Render)
# ---------------------------------------------------------------------------
BROKER_MQTT = os.getenv("MQTT_BROKER", "broker.hivemq.com")
# ¿Cómo se conecta el SERVIDOR al broker?
#   "websockets" (por defecto): WebSocket seguro (TLS) en el puerto 8884, el
#       MISMO camino que usa el navegador. Es el que mejor pasa los firewalls
#       de la nube (en Render el puerto 1883 sin cifrar se caía).
#   "tcp": MQTT clásico en el puerto 1883 (el que usa el ESP32 en Wokwi).
TRANSPORTE_MQTT = os.getenv("MQTT_TRANSPORTE", "websockets").lower()
PUERTO_MQTT = int(os.getenv("MQTT_PUERTO", "8884" if TRANSPORTE_MQTT == "websockets" else "1883"))
RUTA_WEBSOCKET_MQTT = "/mqtt"
# Dirección del broker para el NAVEGADOR (WebSocket seguro: la página en
# Render es https y el navegador exige conexiones seguras).
URL_WEBSOCKET_MQTT = os.getenv("MQTT_URL_WEBSOCKET", "wss://broker.hivemq.com:8884/mqtt")
# El broker es público: el prefijo funciona como "nombre del canal". Debe ser
# IGUAL en el firmware (PREFIJO_MQTT) y aquí.
PREFIJO_MQTT = os.getenv("MQTT_PREFIJO", "utp/nutrivision-iot/gomez-guapacha")

TEMA_TELEMETRIA = f"{PREFIJO_MQTT}/telemetria"
TEMA_VISION = f"{PREFIJO_MQTT}/vision"
TEMA_COMANDOS = f"{PREFIJO_MQTT}/comandos"
TEMA_ALERTAS = f"{PREFIJO_MQTT}/alertas"
TEMA_PRESENCIA = f"{PREFIJO_MQTT}/presencia"

SEGUNDOS_KEEPALIVE = 20

# Estado interno del canal.
_cliente = None
_conectado = threading.Event()
_funciones = {}
# Último mensaje de visión: se vuelve a publicar cada vez que el servidor se
# (re)conecta al broker, para que el ESP32 nunca se quede con una fruta vieja.
_ultima_vision = None
_pid_cliente = None


def mqtt_disponible():
    """True si la librería paho-mqtt está instalada y MQTT no fue desactivado."""
    return mqtt is not None and os.getenv("MQTT_ACTIVO", "1") == "1"


def canal_conectado():
    """True si el servidor está conectado al broker en este momento."""
    return _conectado.is_set()


def configuracion_para_navegador():
    """Datos que la página necesita para conectarse al mismo broker."""
    return {
        "activo": mqtt_disponible(),
        "url_websocket": URL_WEBSOCKET_MQTT,
        "tema_telemetria": TEMA_TELEMETRIA,
        "tema_comandos": TEMA_COMANDOS,
        "tema_presencia": TEMA_PRESENCIA,
        "tema_vision": TEMA_VISION,
    }


# ---------------------------------------------------------------------------
# Callbacks de paho-mqtt (se ejecutan en el hilo de red de MQTT)
# ---------------------------------------------------------------------------

def _al_conectar(cliente, _datos, _banderas, codigo, _propiedades=None):
    if codigo != 0:
        print(f"[MQTT] El broker rechazó la conexión (código {codigo}).")
        return
    _conectado.set()
    cliente.subscribe([(TEMA_TELEMETRIA, 0), (TEMA_ALERTAS, 1), (TEMA_PRESENCIA, 1)])
    print(f"[MQTT] Conectado a {BROKER_MQTT}:{PUERTO_MQTT} ({TRANSPORTE_MQTT}) · prefijo '{PREFIJO_MQTT}'")
    if _ultima_vision is not None:
        _publicar(TEMA_VISION, _ultima_vision, retener=True)


def _al_desconectar(_cliente, _datos, *_argumentos):
    _conectado.clear()
    print("[MQTT] Desconectado del broker (paho reintentará solo).")


def _al_recibir_mensaje(_cliente, _datos, mensaje):
    """Reparte cada mensaje entrante a la función que lo procesa en app.py."""
    texto = mensaje.payload.decode("utf-8", errors="replace").strip()
    try:
        if mensaje.topic == TEMA_PRESENCIA:
            _funciones["presencia"](texto.lower() == "online")
            return
        datos = json.loads(texto)
        if not isinstance(datos, dict):
            return
        if mensaje.topic == TEMA_TELEMETRIA:
            _funciones["telemetria"](datos)
        elif mensaje.topic == TEMA_ALERTAS:
            _funciones["alerta"](datos)
    except (ValueError, KeyError) as error:
        print(f"[MQTT] Mensaje ignorado en {mensaje.topic}: {error}")
    except Exception as error:  # un mensaje raro nunca debe tumbar el hilo de MQTT
        print(f"[MQTT] Error procesando {mensaje.topic}: {error!r}")


# ---------------------------------------------------------------------------
# API pública del módulo (la usa app.py)
# ---------------------------------------------------------------------------

# [OBJETIVO 3] [CRITERIO 7] Canal MQTT en tiempo real (~0,2 s) entre servidor, web y ESP32.
def iniciar_canal_mqtt(al_recibir_telemetria, al_recibir_alerta, al_cambiar_presencia):
    """
    Conecta el servidor al broker en un hilo de fondo (no bloquea Flask).
    Recibe las funciones de app.py que procesan cada tipo de mensaje.
    """
    global _cliente, _pid_cliente
    # Por PID: si el proceso es una copia (fork) del que creó el cliente, el
    # hilo de red no existe en la copia y hay que crear un cliente nuevo.
    if not mqtt_disponible() or (_cliente is not None and _pid_cliente == os.getpid()):
        return
    _pid_cliente = os.getpid()
    _conectado.clear()
    _funciones.update(
        telemetria=al_recibir_telemetria, alerta=al_recibir_alerta, presencia=al_cambiar_presencia,
    )
    # Id aleatorio: si el servidor corre en Render y en local a la vez, cada
    # uno necesita su propio id o el broker desconectaría al otro.
    identificador = f"nutrivision-servidor-{uuid.uuid4().hex[:8]}"
    usa_websockets = TRANSPORTE_MQTT == "websockets"
    _cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=identificador,
                           transport="websockets" if usa_websockets else "tcp")
    if usa_websockets:
        _cliente.ws_set_options(path=RUTA_WEBSOCKET_MQTT)
        # wss:// = WebSocket cifrado, como en el navegador. certifi trae los
        # certificados raíz (viene con requests), así funciona en Mac y Render.
        _cliente.tls_set(ca_certs=certifi.where() if certifi else None)
    _cliente.on_connect = _al_conectar
    _cliente.on_disconnect = _al_desconectar
    _cliente.on_message = _al_recibir_mensaje
    _cliente.reconnect_delay_set(min_delay=1, max_delay=15)
    try:
        _cliente.connect_async(BROKER_MQTT, PUERTO_MQTT, keepalive=SEGUNDOS_KEEPALIVE)
        _cliente.loop_start()  # hilo propio de paho: lee y reconecta solo
    except Exception as error:
        print(f"[MQTT] No se pudo iniciar el canal ({error!r}). Se usará solo HTTP.")


# [CRITERIO 2] Servidor -> ESP32: solo fruta, % de manchas y % de moho.
def publicar_vision(fruta, porcentaje_manchas, porcentaje_moho, version):
    """Envía al ESP32 la fruta reconocida. RETENIDO: si el ESP32 se conecta
    después, el broker se lo entrega igual."""
    global _ultima_vision
    _ultima_vision = {
        "fruta": fruta, "porcentaje_manchas": round(float(porcentaje_manchas), 1),
        "porcentaje_moho": round(float(porcentaje_moho), 1), "version": version,
        "marca_tiempo": round(time.time(), 2),
    }
    return _publicar(TEMA_VISION, _ultima_vision, retener=True)


def publicar_comando(comando):
    """Envía un comando remoto al ESP32 (llega en ~0,2 s). True si salió."""
    return _publicar(TEMA_COMANDOS, {"comando": comando, "marca_tiempo": round(time.time(), 2)})


def _publicar(tema, datos, retener=False):
    if _cliente is None or not canal_conectado():
        return False
    resultado = _cliente.publish(tema, json.dumps(datos, ensure_ascii=False), qos=1, retain=retener)
    return resultado.rc == mqtt.MQTT_ERR_SUCCESS
