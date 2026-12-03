"""
app.py - Servidor web de NutriVision IoT (Flask).

Es el "cerebro central" del sistema: une la visión artificial, la red neuronal,
el ESP32 (real en Wokwi o simulado) y la interfaz web.

Dos modos de operación:
    WOKWI       -> "Modo IoT en Vivo": el ESP32 simulado en Wokwi publica su
                   telemetría por MQTT varias veces por segundo (canal_mqtt.py)
                   y recibe al instante la fruta detectada y los comandos.
                   Respaldo: POST /api/esp32/sincronizar por HTTP cada 2 s.
    LABORATORIO -> "Modo Laboratorio Virtual 3D": respaldo sin ESP32. El
                   servidor simula peso y gas coherentes con la muestra elegida
                   (con un poco de ruido para que parezca una medición real).

Hilos de fondo (arrancan al importar el módulo, ver iniciar_servicios_de_fondo):
    - canal MQTT (paho-mqtt), bot de Telegram (bot_telegram.py) y un
      "vigilante" que simula el laboratorio, detecta conexiones del ESP32 y
      decide cuándo mandar un reporte automático a Telegram.

Ejecutar en local:   .venv/bin/python app.py   ->   http://localhost:5050
En Render se usa gunicorn (ver Procfile) y el puerto llega en la variable PORT.
"""

# ============================================================================
#  MAPA PARA LA SUSTENTACIÓN (en VS Code: Ctrl+Shift+F o Cmd+Shift+F busca la
#  etiqueta en TODO el proyecto). Lista completa en README.md.
#    [OBJETIVO 2] Visión artificial    [OBJETIVO 3] Comunicación con el ESP32
#    [OBJETIVO 4] Telegram             [OBJETIVO 5] Validación y análisis de error
#    [CRITERIO 2] Visión en el servidor, [CRITERIO 4] secretos en variables de
#    entorno, [CRITERIO 6] fusión de sensores, [CRITERIO 7] MQTT + respaldo HTTP
# ============================================================================

import base64
import json
import os
import random
import threading
import time
from collections import deque
from hmac import compare_digest
from pathlib import Path
from threading import Lock

import cv2
import joblib
import numpy as np
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv(Path(__file__).resolve().parent / ".env")  # antes de importar el bot

import bot_telegram
import canal_mqtt
from aislador_fruta import aislar_fruta
from motor_vision import analizar_imagen, cargar_imagen_bgr
from reglas_estado import (
    DESCRIPCION_ESTADO, GAS_LIMITE_FRESCA, GAS_LIMITE_MADURA, PESO_MINIMO_FRUTA_G,
    diagnosticar_estado, diagnosticar_estado_solo_vision,
)

# ---------------------------------------------------------------------------
# Rutas de archivos y constantes del sistema
# ---------------------------------------------------------------------------
CARPETA_PROYECTO = Path(__file__).resolve().parent
ARCHIVO_MODELO = CARPETA_PROYECTO / "modelo_frutas.joblib"
ARCHIVO_DATASET = CARPETA_PROYECTO / "datos_dataset.json"
ARCHIVO_METRICAS = CARPETA_PROYECTO / "metricas_modelo.json"

MODO_WOKWI = "WOKWI"
MODO_LABORATORIO = "LABORATORIO"

SEGUNDOS_TIMEOUT_WOKWI = 12        # HTTP: sin sincronizar en 12 s -> DESCONECTADO (envío cada 2 s + hasta 8 s de espera HTTPS)
SEGUNDOS_TIMEOUT_WOKWI_MQTT = 5    # MQTT: el ESP32 publica al menos 1 vez por segundo
SEGUNDOS_ENTRE_PUNTOS_HISTORIAL = 0.5  # MQTT llega varias veces/s: la gráfica guarda 2 puntos/s
SEGUNDOS_ESTABILIDAD_REPORTE = 2.0 # el estado debe mantenerse 2 s antes de avisar por Telegram
SEGUNDOS_CICLO_VIGILANTE = 0.5
SEGUNDOS_VIGENCIA_COMANDO = 10     # un comando no entregado en 10 s caduca
SEGUNDOS_ENTRE_LECTURAS_LAB = 1.0  # una lectura simulada por segundo
# Fotos reales: si el detector YOLOX está así de seguro y no coincide con la
# red neuronal, se confía en el detector (vio la foto completa, con contexto).
CONFIANZA_DETECTOR_PARA_DECIDIR = 0.60
TAMANO_HISTORIAL = 120             # puntos guardados para las gráficas
PUNTOS_HISTORIAL_RESPUESTA = 60    # puntos enviados al navegador

# Los umbrales de decisión (gas 1500/2500, manchas 15/35 %, banano 52 %)
# viven en reglas_estado.py: los MISMOS del firmware del ESP32.

# Banda de gas ADC que corresponde a cada estado según los umbrales.
BANDA_GAS_POR_ESTADO = {
    "FRESCA": (0, GAS_LIMITE_FRESCA - 1),
    "MADURA": (GAS_LIMITE_FRESCA, GAS_LIMITE_MADURA - 1),
    "PODRIDA": (GAS_LIMITE_MADURA, 4095),
}

# ADC de 12 bits del ESP32 (0 a 4095) con referencia de 3,3 V.
ADC_MAXIMO = 4095
VOLTAJE_REFERENCIA = 3.3

# Valores nutricionales de referencia por cada 100 g (USDA FoodData Central).
# [OBJETIVO 3] Tabla nutricional (USDA): base del cálculo de calorías y azúcares.
NUTRICION_POR_100G = {
    "Manzana": {"calorias_kcal": 52, "azucares_g": 10.4},
    "Banano":  {"calorias_kcal": 89, "azucares_g": 12.2},
    "Naranja": {"calorias_kcal": 47, "azucares_g": 9.4},
}

COMANDOS_PERMITIDOS = {
    "tara": "Tara remota (poner la báscula en cero)",
    "quitar_tara": "Quitar la tara (volver al cero original)",
    "buzzer": "Probar el buzzer",
    "probar_led": "Probar el LED RGB",
    "reiniciar_alerta": "Reiniciar la alerta de PODRIDA",
}

# ---------------------------------------------------------------------------
# Carga de recursos (una sola vez al iniciar)
# ---------------------------------------------------------------------------

def cargar_recursos():
    """Carga la red neuronal entrenada, la metadata del dataset y las métricas."""
    paquete_modelo = joblib.load(ARCHIVO_MODELO)
    muestras = json.loads(ARCHIVO_DATASET.read_text(encoding="utf-8"))
    metricas = json.loads(ARCHIVO_METRICAS.read_text(encoding="utf-8"))
    return paquete_modelo["modelo"], muestras, metricas


modelo_frutas, muestras_dataset, metricas_modelo = cargar_recursos()
muestras_por_id = {muestra["id"]: muestra for muestra in muestras_dataset}

# ---------------------------------------------------------------------------
# Estado del sistema en memoria
# ---------------------------------------------------------------------------
# Un solo diccionario con todo lo que el servidor "recuerda". El candado (Lock)
# evita que dos peticiones simultáneas lo modifiquen a la vez.
candado_estado = Lock()
estado_sistema = {
    "modo": MODO_LABORATORIO,
    "ultima_sincronizacion_wokwi": 0.0,
    "canal_esp32": None,           # "MQTT" (tiempo real) o "HTTP" (respaldo)
    "esp32_presente_mqtt": False,  # mensaje de presencia online/offline del ESP32
    "estado_reportado_esp32": None,
    "alerta_enviada_esp32": False,
    "lectura_actual": {"peso_gramos": 0.0, "gas_adc": 0, "voltaje_adc": 0.0},
    "muestra_colocada": None,      # muestra del dataset que está "sobre la báscula"
    "ultimo_analisis": None,       # resultado completo del último análisis visual
    # Sube en 1 con cada análisis nuevo. Arranca en la hora actual (segundos)
    # y no en 0: si Render se reinicia, las versiones nuevas nunca repiten una
    # vieja (el ESP32 ignora un análisis con la misma versión que ya tiene).
    "version_analisis": int(time.time()),
    "cola_comandos": [],           # [{"comando", "marca_tiempo"}] pendientes para el ESP32
    "historial": deque(maxlen=TAMANO_HISTORIAL),
    "registro_pruebas": [],        # pruebas ejecutadas para el análisis de error
    "offset_tara_lab_g": 0.0,
    "tara_aplicada": False,        # True desde la tara hasta quitarla o volver a pesar algo
    "tara_activa_esp32": False,    # el ESP32 reporta si tiene una tara aplicada
    "ultima_lectura_lab": 0.0,
}

# ---------------------------------------------------------------------------
# Funciones de negocio
# ---------------------------------------------------------------------------

def adc_a_voltaje(valor_adc):
    """Convierte la lectura ADC de 12 bits a voltios (aproximación lineal)."""
    return round(valor_adc * VOLTAJE_REFERENCIA / ADC_MAXIMO, 3)


# [OBJETIVO 3] Cálculo nutricional: (peso / 100) × valor por cada 100 g.
def estimar_nutricion(fruta, peso_gramos):
    """cantidad = (peso / 100) × valor por 100 g. Es una estimación de la
    porción, no una medición química de la fruta."""
    valores = NUTRICION_POR_100G.get(fruta)
    if valores is None or peso_gramos <= 0:
        return {"calorias_kcal": 0.0, "azucares_g": 0.0}
    factor = peso_gramos / 100.0
    return {
        "calorias_kcal": round(valores["calorias_kcal"] * factor, 1),
        "azucares_g": round(valores["azucares_g"] * factor, 1),
    }


# [OBJETIVO 2] La red neuronal (comité de 5 MLP) decide qué fruta es.
def predecir_fruta(caracteristicas):
    """Pasa el vector de características por la red neuronal y devuelve la
    fruta más probable y la probabilidad de cada clase."""
    probabilidades = modelo_frutas.predict_proba([caracteristicas])[0]
    clases = list(modelo_frutas.classes_)
    indice_ganador = int(np.argmax(probabilidades))
    return clases[indice_ganador], {
        clase: round(float(prob), 4) for clase, prob in zip(clases, probabilidades)
    }


def wokwi_conectado():
    """
    CONECTADO si el ESP32 dio señales de vida hace poco:
      - Por MQTT publica cada segundo: 5 s sin datos = desconectado. Además, si
        el broker avisa "offline" (última voluntad), se desconecta al instante.
      - Por HTTP sincroniza cada 2 s y puede tardar hasta 8 s: margen de 12 s.
    """
    segundos = time.time() - estado_sistema["ultima_sincronizacion_wokwi"]
    if estado_sistema["canal_esp32"] == "MQTT":
        return estado_sistema["esp32_presente_mqtt"] and segundos < SEGUNDOS_TIMEOUT_WOKWI_MQTT
    return segundos < SEGUNDOS_TIMEOUT_WOKWI


def comandos_vigentes():
    """
    Comandos de la cola que aún no caducan. ¿Por qué caducan? Si el ESP32
    está apagado y alguien pulsa "Tara", no queremos que minutos después,
    al reconectarse, haga una tara sorpresa con otra fruta encima.
    """
    limite = time.time() - SEGUNDOS_VIGENCIA_COMANDO
    estado_sistema["cola_comandos"] = [
        item for item in estado_sistema["cola_comandos"] if item["marca_tiempo"] >= limite
    ]
    return [item["comando"] for item in estado_sistema["cola_comandos"]]


def agregar_ruido(valor, desviacion):
    """Ruido gaussiano: imita las pequeñas variaciones de un sensor real."""
    return valor + random.gauss(0, desviacion)


# [OBJETIVO 5] Modo Laboratorio Virtual 3D: valida el sistema sin el ESP32.
def simular_lectura_laboratorio():
    """
    Modo Laboratorio: genera la lectura que daría la báscula y el MQ-135 con
    la muestra colocada. Peso = patrón ± ~1,5 g; gas = esperado ± ~3 %.
    Sin fruta, la báscula marca ~0 g y el gas queda en un nivel base de aire.
    """
    muestra = estado_sistema["muestra_colocada"]
    if muestra is None:
        peso = agregar_ruido(0.0, 0.3)
        gas = agregar_ruido(450, 15)
    else:
        peso = agregar_ruido(muestra["peso_patron_g"], 1.5)
        gas = agregar_ruido(muestra["gas_esperado_adc"], muestra["gas_esperado_adc"] * 0.03)
        # El ruido no debe cruzar un umbral: si una fruta MADURA con gas
        # cercano a 2500 saltara a PODRIDA y volviera, el LED y el
        # buzzer parpadearían sin que la fruta haya cambiado.
        gas_minimo, gas_maximo = BANDA_GAS_POR_ESTADO.get(muestra.get("estado_real"), (0, ADC_MAXIMO))
        gas = min(max(gas, gas_minimo), gas_maximo)

    peso = max(0.0, peso - estado_sistema["offset_tara_lab_g"])
    gas = int(min(ADC_MAXIMO, max(0, gas)))
    return {"peso_gramos": round(peso, 1), "gas_adc": gas, "voltaje_adc": adc_a_voltaje(gas)}


def registrar_lectura(lectura, origen):
    """Guarda la lectura como actual y la agrega al historial de gráficas
    (como máximo 2 puntos por segundo, aunque MQTT llegue más rápido)."""
    estado_sistema["lectura_actual"] = lectura
    # Si después de una tara se vuelve a pesar algo, el aviso "TARA APLICADA"
    # ya no aplica: la báscula está midiendo con normalidad.
    if lectura["peso_gramos"] > PESO_MINIMO_FRUTA_G:
        estado_sistema["tara_aplicada"] = False
    historial = estado_sistema["historial"]
    if historial and time.time() - historial[-1]["marca_tiempo"] < SEGUNDOS_ENTRE_PUNTOS_HISTORIAL:
        return
    historial.append({
        "marca_tiempo": round(time.time(), 2),
        "origen": origen,
        **lectura,
    })


def estado_actual_diagnosticado():
    """Estado fusionado (gas + manchas) con la lectura y el análisis actuales.
    Si no hay peso sobre la báscula devuelve ESPERA, o TARA APLICADA si el
    plato quedó en cero por una tara."""
    analisis = estado_sistema["ultimo_analisis"]
    lectura = estado_sistema["lectura_actual"]
    if lectura["peso_gramos"] <= PESO_MINIMO_FRUTA_G:
        # En Wokwi manda la bandera del propio ESP32 (sabe si tiene tara activa).
        tara = estado_sistema["tara_aplicada"] or (
            estado_sistema["modo"] == MODO_WOKWI and estado_sistema["tara_activa_esp32"])
        return "TARA APLICADA" if tara else "ESPERA"
    manchas = analisis["porcentaje_manchas"] if analisis else 0.0
    moho = analisis["porcentaje_moho"] if analisis else 0.0
    fruta = analisis["fruta_predicha"] if analisis else None
    return diagnosticar_estado(lectura["gas_adc"], manchas, fruta, lectura["peso_gramos"], moho)


def aplicar_lectura_en_vivo(analisis_copia):
    """
    Recalcula sobre la copia que se envía al navegador los datos que dependen
    del peso EN VIVO: estado, calorías, azúcares y veredicto de estado.
    ¿Por qué? Si se hace tara o se retira la fruta, el panel debe decir
    0.0 kcal y ESPERA / TARA APLICADA, no seguir mostrando la porción anterior.
    """
    lectura = estado_sistema["lectura_actual"]
    estado = estado_actual_diagnosticado()
    analisis_copia["estado_diagnosticado"] = estado
    analisis_copia["descripcion_estado"] = DESCRIPCION_ESTADO.get(estado, "")
    analisis_copia["lectura_usada"] = lectura
    analisis_copia["nutricion"] = estimar_nutricion(analisis_copia["fruta_predicha"], lectura["peso_gramos"])
    if estado in ("ESPERA", "TARA APLICADA"):
        analisis_copia["nutricion"] = {"calorias_kcal": 0.0, "azucares_g": 0.0}
        analisis_copia["veredicto_estado"] = "EN ESPERA"
    elif analisis_copia.get("muestra"):
        acierto = estado == analisis_copia["muestra"]["estado_real"]
        analisis_copia["veredicto_estado"] = "ACIERTO" if acierto else "ERROR"
    return analisis_copia


def imagen_a_base64(imagen_bgr):
    """Codifica una imagen OpenCV como JPEG en base64 (para enviarla en el JSON)."""
    _, buffer = cv2.imencode(".jpg", imagen_bgr, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return base64.b64encode(buffer.tobytes()).decode("ascii")


# [OBJETIVO 2] [CRITERIO 2] La visión corre en el SERVIDOR: MobileNetV2 no cabe en los 520 KB del ESP32.
def analizar_muestra(origen_imagen, muestra=None):
    """
    Corre el análisis visual completo sobre una foto:
        1. motor_vision: segmentación, % de manchas y características.
        2. Red neuronal: qué fruta es y con qué confianza.
    Si la foto viene del dataset, también compara contra la etiqueta real.

    Fotos del usuario (cámara o archivo): antes se AÍSLA la fruta del fondo
    (aislador_fruta.py: YOLOX + GrabCut) y se pega sobre blanco, para que el
    análisis vea lo mismo que vio al entrenar. Las fotos del dataset no pasan
    por este paso: ya están sobre fondo blanco.
    """
    aislamiento = None
    if muestra is None:
        aislamiento = aislar_fruta(cargar_imagen_bgr(origen_imagen))
        origen_imagen = aislamiento["imagen_aislada"]

    resultado_vision = analizar_imagen(origen_imagen)
    if not resultado_vision["segmentacion_valida"]:
        raise ValueError(
            "No se encontró una fruta clara en la foto. Usa un fondo claro y "
            "que la fruta ocupe buena parte de la imagen."
        )

    fruta_predicha, probabilidades = predecir_fruta(resultado_vision["caracteristicas"])
    fuente_fruta = "red_neuronal"
    if (aislamiento and aislamiento["fruta_detector"]
            and aislamiento["confianza_detector"] >= CONFIANZA_DETECTOR_PARA_DECIDIR
            and aislamiento["fruta_detector"] != fruta_predicha):
        fruta_predicha, fuente_fruta = aislamiento["fruta_detector"], "detector_yolox"
    manchas = resultado_vision["porcentaje_manchas"]
    moho = resultado_vision["porcentaje_moho"]

    analisis = {
        "fruta_predicha": fruta_predicha,
        "confianza": aislamiento["confianza_detector"] if fuente_fruta == "detector_yolox" else probabilidades[fruta_predicha],
        "fuente_fruta": fuente_fruta,
        "probabilidades": probabilidades,
        "porcentaje_manchas": manchas,
        "porcentaje_moho": moho,
        "estado_por_vision": diagnosticar_estado_solo_vision(manchas, fruta_predicha, moho),
        "imagen_anotada_base64": resultado_vision["imagen_anotada_base64"],
        "origen": "dataset" if muestra else "foto_usuario",
        "muestra": None,
        "veredicto_fruta": "SIN REFERENCIA",
        "metodo_aislamiento": aislamiento["metodo"] if aislamiento else "dataset",
        "fruta_detector": aislamiento["fruta_detector"] if aislamiento else None,
        "confianza_detector": aislamiento["confianza_detector"] if aislamiento else 0.0,
    }
    if aislamiento and aislamiento["imagen_deteccion"] is not None:
        # Foto original con la caja del detector y la silueta: se muestra en la web.
        analisis["imagen_original_base64"] = imagen_a_base64(aislamiento["imagen_deteccion"])
    if muestra:
        analisis["muestra"] = muestra
        analisis["veredicto_fruta"] = "ACIERTO" if fruta_predicha == muestra["fruta"] else "ERROR"
    return analisis


# [CRITERIO 6] Fusión de sensores: gas + manchas + moho -> estado de la fruta.
def completar_diagnostico(analisis, lectura):
    """Agrega al análisis el estado fusionado, la nutrición y el veredicto de
    estado (solo si hay etiqueta real del dataset)."""
    estado = diagnosticar_estado(lectura["gas_adc"], analisis["porcentaje_manchas"], analisis["fruta_predicha"],
                                 porcentaje_moho=analisis["porcentaje_moho"])
    analisis["estado_diagnosticado"] = estado
    analisis["descripcion_estado"] = DESCRIPCION_ESTADO.get(estado, "")
    analisis["lectura_usada"] = lectura
    analisis["nutricion"] = estimar_nutricion(analisis["fruta_predicha"], lectura["peso_gramos"])
    muestra = analisis["muestra"]
    if muestra:
        analisis["veredicto_estado"] = "ACIERTO" if estado == muestra["estado_real"] else "ERROR"
    else:
        analisis["veredicto_estado"] = "SIN REFERENCIA"
    return analisis


def registrar_prueba(analisis, lectura, modo):
    """Guarda una prueba con referencia del dataset para el análisis de error."""
    muestra = analisis["muestra"]
    if not muestra:
        return
    estado_sistema["registro_pruebas"].append({
        "numero": len(estado_sistema["registro_pruebas"]) + 1,
        "modo": modo,
        "id_muestra": muestra["id"],
        "fruta_real": muestra["fruta"],
        "fruta_predicha": analisis["fruta_predicha"],
        "estado_real": muestra["estado_real"],
        "estado_diagnosticado": analisis["estado_diagnosticado"],
        "porcentaje_manchas": analisis["porcentaje_manchas"],
        "porcentaje_moho": analisis["porcentaje_moho"],
        "peso_patron_g": muestra["peso_patron_g"],
        "peso_medido_g": lectura["peso_gramos"],
        "gas_adc": lectura["gas_adc"],
        "voltaje_adc": lectura["voltaje_adc"],
    })


CAMPOS_IMAGEN = ("imagen_anotada_base64", "imagen_original_base64")


def analisis_publico(analisis, incluir_imagenes=True):
    """Copia del análisis lista para enviar como JSON. Las imágenes base64
    pesan ~100 KB, así que /api/estado solo las envía cuando el navegador
    todavía no tiene la versión actual del análisis."""
    if not analisis:
        return None
    copia = {k: v for k, v in analisis.items() if k != "pendiente_registro_wokwi"}
    if not incluir_imagenes:
        for campo in CAMPOS_IMAGEN:
            copia.pop(campo, None)
    return copia


# [CRITERIO 2] Al ESP32 solo le llegan 3 datos: fruta, % de manchas y % de moho.
def guardar_nuevo_analisis(analisis):
    """Guarda el análisis como el actual, sube el número de versión y se lo
    envía al ESP32 por MQTT (llega a la OLED en menos de medio segundo)."""
    estado_sistema["version_analisis"] += 1
    analisis["version"] = estado_sistema["version_analisis"]
    estado_sistema["ultimo_analisis"] = analisis
    canal_mqtt.publicar_vision(analisis["fruta_predicha"], analisis["porcentaje_manchas"],
                               analisis["porcentaje_moho"], analisis["version"])


# ---------------------------------------------------------------------------
# Telemetría del ESP32 (la usan MQTT y el endpoint HTTP de respaldo)
# ---------------------------------------------------------------------------

# [OBJETIVO 3] Telemetría del ESP32 (peso, gas, estado), llegue por MQTT o por HTTP.
def procesar_telemetria_esp32(datos, canal):
    """
    Procesa una lectura del ESP32, venga por MQTT o por HTTP.
    Llamar con candado_estado adquirido. Lanza ValueError si los datos no
    son numéricos. Devuelve el análisis actual (o None).
    """
    peso = float(datos.get("peso_gramos", 0))
    gas = int(datos.get("gas_adc", 0))
    voltaje = datos.get("voltaje_adc")
    voltaje = round(float(voltaje), 3) if isinstance(voltaje, (int, float)) else adc_a_voltaje(gas)

    estado_sistema["ultima_sincronizacion_wokwi"] = time.time()
    estado_sistema["canal_esp32"] = canal
    if canal == "MQTT":
        estado_sistema["esp32_presente_mqtt"] = True
    estado_sistema["estado_reportado_esp32"] = datos.get("estado_esp32")
    estado_sistema["alerta_enviada_esp32"] = bool(datos.get("alerta_enviada", False))
    estado_sistema["tara_activa_esp32"] = bool(datos.get("tara_activa", False))

    analisis = estado_sistema["ultimo_analisis"]
    # En Modo Laboratorio las lecturas del ESP32 no se mezclan con las simuladas.
    if estado_sistema["modo"] != MODO_WOKWI:
        return analisis

    lectura = {"peso_gramos": round(peso, 1), "gas_adc": gas, "voltaje_adc": voltaje}
    registrar_lectura(lectura, MODO_WOKWI)
    if analisis:
        completar_diagnostico(analisis, lectura)
        # La prueba se registra una vez, cuando llega la primera lectura con
        # peso real sobre la báscula después de colocar la muestra.
        if analisis.get("pendiente_registro_wokwi") and peso > PESO_MINIMO_FRUTA_G:
            registrar_prueba(analisis, lectura, MODO_WOKWI)
            analisis["pendiente_registro_wokwi"] = False
    return analisis


def al_recibir_telemetria_mqtt(datos):
    """Callback de canal_mqtt: una lectura del ESP32 llegó por MQTT."""
    with candado_estado:
        procesar_telemetria_esp32(datos, "MQTT")


def al_cambiar_presencia_mqtt(en_linea):
    """Callback de canal_mqtt: el ESP32 avisó 'online' o el broker avisó 'offline'."""
    with candado_estado:
        estado_sistema["esp32_presente_mqtt"] = en_linea
        if en_linea:
            estado_sistema["canal_esp32"] = "MQTT"
            estado_sistema["ultima_sincronizacion_wokwi"] = time.time()


# [OBJETIVO 4] Alerta del ESP32 -> bot de Telegram.
def al_recibir_alerta_mqtt(datos):
    """Callback de canal_mqtt: el ESP32 activó su alarma local de PODRIDA."""
    bot_telegram.notificar_alerta_esp32(datos)


# ---------------------------------------------------------------------------
# Comandos remotos (los usan la web, Telegram y el endpoint /api/comando)
# ---------------------------------------------------------------------------

# [OBJETIVO 3] [OBJETIVO 4] Comandos remotos (web y Telegram) hacia el ESP32.
def ejecutar_comando_remoto(comando, ya_entregado_por_mqtt=False):
    """
    Aplica un comando. Llamar con candado_estado adquirido.
    Modo Wokwi: se entrega al ESP32 por el camino más rápido disponible:
        1. Si la página ya lo publicó por MQTT, no se repite.
        2. Si el ESP32 está en MQTT, el servidor lo publica (~0,2 s).
        3. Si no, queda en la cola HTTP y sale en la próxima sincronización.
    Modo Laboratorio: se aplica al gemelo virtual.
    Devuelve el canal usado: "MQTT", "COLA_HTTP" o "LABORATORIO".
    """
    canal = "LABORATORIO"
    if estado_sistema["modo"] == MODO_WOKWI:
        esp32_en_mqtt = estado_sistema["canal_esp32"] == "MQTT" and wokwi_conectado()
        if esp32_en_mqtt and (ya_entregado_por_mqtt or canal_mqtt.publicar_comando(comando)):
            canal = "MQTT"
        else:
            # Solo se encola para el ESP32 real: así no recibe comandos
            # "viejos" que se dieron mientras se usaba el laboratorio virtual.
            estado_sistema["cola_comandos"].append({"comando": comando, "marca_tiempo": time.time()})
            canal = "COLA_HTTP"
    if comando == "tara":
        estado_sistema["tara_aplicada"] = True
        if estado_sistema["modo"] == MODO_LABORATORIO:
            # Tara virtual: lo que pesa ahora pasa a ser el nuevo cero.
            estado_sistema["offset_tara_lab_g"] += estado_sistema["lectura_actual"]["peso_gramos"]
    if comando == "quitar_tara":
        # Vuelve al cero original: la báscula mide otra vez el peso completo.
        estado_sistema["tara_aplicada"] = False
        estado_sistema["offset_tara_lab_g"] = 0.0
    if comando == "reiniciar_alerta":
        estado_sistema["alerta_enviada_esp32"] = False
    return canal


# ---------------------------------------------------------------------------
# Aplicación Flask y endpoints
# ---------------------------------------------------------------------------
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024  # fotos de máximo 8 MB
app.json.ensure_ascii = False
app.json.sort_keys = False


def respuesta_error(mensaje, codigo=400):
    return jsonify({"ok": False, "error": mensaje}), codigo


@app.errorhandler(413)
def foto_demasiado_grande(_error):
    return respuesta_error("La foto supera el límite de 8 MB.", 413)


@app.get("/")
def pagina_principal():
    return render_template("index.html")


# [OBJETIVO 3] [CRITERIO 7] Endpoint de respaldo HTTP que usa el ESP32 cuando MQTT no responde.
@app.post("/api/esp32/sincronizar")
def sincronizar_esp32():
    """
    Canal HTTP de RESPALDO con el ESP32 (se usa si MQTT no está disponible).
    El ESP32 ENVÍA: peso_gramos, gas_adc, voltaje_adc, estado_esp32, alerta_enviada.
    El servidor RESPONDE: fruta, porcentaje_manchas, porcentaje_moho, estado_diagnosticado y los
    comandos remotos pendientes (se entregan UNA sola vez y se borran).
    """
    datos = request.get_json(silent=True)
    if not isinstance(datos, dict):
        return respuesta_error("Se esperaba un JSON con las lecturas del ESP32.")

    with candado_estado:
        alerta_antes = estado_sistema["alerta_enviada_esp32"]
        try:
            analisis = procesar_telemetria_esp32(datos, "HTTP")
        except (TypeError, ValueError):
            return respuesta_error("peso_gramos y gas_adc deben ser numéricos.")
        # Por HTTP no existe el tema "alertas": se detecta el cambio de bandera.
        if estado_sistema["alerta_enviada_esp32"] and not alerta_antes:
            bot_telegram.notificar_alerta_esp32({
                "fruta": analisis["fruta_predicha"] if analisis else "—",
                "peso_gramos": datos.get("peso_gramos", 0), "gas_adc": datos.get("gas_adc", 0),
            })

        comandos = comandos_vigentes()
        estado_sistema["cola_comandos"] = []
        manchas = analisis["porcentaje_manchas"] if analisis else 0.0
        moho = analisis["porcentaje_moho"] if analisis else 0.0
        fruta = analisis["fruta_predicha"] if analisis else None
        return jsonify({
            "ok": True,
            "fruta": fruta or "Ninguna",
            "porcentaje_manchas": manchas,
            "porcentaje_moho": moho,
            "estado_diagnosticado": diagnosticar_estado(
                int(datos.get("gas_adc", 0)), manchas, fruta, float(datos.get("peso_gramos", 0)), moho,
            ),
            "comandos": comandos,
        })


@app.get("/api/estado")
def obtener_estado():
    """Foto completa del sistema para la interfaz (se consulta cada segundo).
    Parámetro opcional ?version_analisis=N: versión que ya tiene el navegador."""
    version_cliente = request.args.get("version_analisis", type=int)
    with candado_estado:
        ahora = time.time()

        analisis_en_vivo = analisis_publico(
            estado_sistema["ultimo_analisis"],
            incluir_imagenes=version_cliente != estado_sistema["version_analisis"],
        )
        if analisis_en_vivo:
            aplicar_lectura_en_vivo(analisis_en_vivo)

        segundos_sin_sync = None
        if estado_sistema["ultima_sincronizacion_wokwi"]:
            segundos_sin_sync = round(ahora - estado_sistema["ultima_sincronizacion_wokwi"], 1)

        return jsonify({
            "ok": True,
            "modo": estado_sistema["modo"],
            "conexion_wokwi": "CONECTADO" if wokwi_conectado() else "DESCONECTADO",
            "canal_esp32": estado_sistema["canal_esp32"],
            "mqtt_servidor_conectado": canal_mqtt.canal_conectado(),
            "segundos_desde_ultima_sincronizacion": segundos_sin_sync,
            "estado_reportado_esp32": estado_sistema["estado_reportado_esp32"],
            "alerta_enviada_esp32": estado_sistema["alerta_enviada_esp32"],
            "lectura_actual": estado_sistema["lectura_actual"],
            "estado_diagnosticado": estado_actual_diagnosticado(),
            "descripcion_estado": DESCRIPCION_ESTADO.get(estado_actual_diagnosticado(), ""),
            "comandos_pendientes": comandos_vigentes(),
            "historial": list(estado_sistema["historial"])[-PUNTOS_HISTORIAL_RESPUESTA:],
            "tara_aplicada": estado_sistema["tara_aplicada"],
            "tara_activa_esp32": estado_sistema["tara_activa_esp32"],
            "ultimo_analisis": analisis_en_vivo,
            "total_pruebas": len(estado_sistema["registro_pruebas"]),
            "telegram": bot_telegram.estado_bot(),
        })


@app.post("/api/modo")
def cambiar_modo():
    """Cambia entre Modo IoT en Vivo (WOKWI) y Modo Laboratorio Virtual 3D."""
    datos = request.get_json(silent=True) or {}
    modo = str(datos.get("modo", "")).upper()
    if modo not in (MODO_WOKWI, MODO_LABORATORIO):
        return respuesta_error("Modo inválido. Usa 'WOKWI' o 'LABORATORIO'.")
    with candado_estado:
        aplicar_modo(modo)
    return jsonify({"ok": True, "modo": modo})


def aplicar_modo(modo):
    """Cambia de modo. Llamar con candado_estado adquirido. Al cambiar se
    limpian lecturas e historial para no mezclar datos simulados y reales."""
    if estado_sistema["modo"] != modo:
        estado_sistema["lectura_actual"] = {"peso_gramos": 0.0, "gas_adc": 0, "voltaje_adc": 0.0}
        estado_sistema["historial"].clear()
        estado_sistema["ultima_lectura_lab"] = 0.0
    estado_sistema["modo"] = modo


@app.get("/api/dataset")
def listar_dataset():
    """Las 105 muestras del dataset para la galería filtrable."""
    return jsonify({"ok": True, "total": len(muestras_dataset), "muestras": muestras_dataset})


@app.post("/api/dataset/seleccionar")
def seleccionar_muestra():
    """
    Coloca una muestra del dataset "sobre la báscula".
    Body: {"id": 17}  o  {"aleatoria": true}
    Corre el análisis REAL (OpenCV + red neuronal) y lo compara con la etiqueta.
    """
    datos = request.get_json(silent=True) or {}
    if datos.get("aleatoria"):
        muestra = random.choice(muestras_dataset)
    else:
        try:
            muestra = muestras_por_id[int(datos.get("id"))]
        except (TypeError, ValueError, KeyError):
            return respuesta_error(f"Muestra no encontrada. Envía un 'id' entre 1 y {len(muestras_dataset)}.", 404)
    if not (CARPETA_PROYECTO / muestra["ruta_imagen"]).is_file():
        return respuesta_error("Imagen del dataset ausente. Usa Subir foto o restaura static/dataset.", 404)

    try:
        modo, analisis = colocar_muestra(muestra)
    except ValueError as error:
        return respuesta_error(str(error))
    return jsonify({"ok": True, "modo": modo, "analisis": analisis_publico(analisis)})


def colocar_muestra(muestra):
    """Analiza una muestra del dataset y la deja "sobre la báscula".
    Devuelve (modo, análisis). Lo usan la web y el bot de Telegram."""
    analisis = analizar_muestra(CARPETA_PROYECTO / muestra["ruta_imagen"], muestra)
    with candado_estado:
        estado_sistema["muestra_colocada"] = muestra
        estado_sistema["offset_tara_lab_g"] = 0.0
        estado_sistema["tara_aplicada"] = False
        modo = estado_sistema["modo"]

        if modo == MODO_LABORATORIO:
            lectura = simular_lectura_laboratorio()
            registrar_lectura(lectura, MODO_LABORATORIO)
            estado_sistema["ultima_lectura_lab"] = time.time()
            completar_diagnostico(analisis, lectura)
            registrar_prueba(analisis, lectura, MODO_LABORATORIO)
        else:
            # En Wokwi el peso y el gas los mide el ESP32: el diagnóstico se
            # completa cuando llegue la próxima sincronización.
            completar_diagnostico(analisis, estado_sistema["lectura_actual"])
            analisis["pendiente_registro_wokwi"] = True

        guardar_nuevo_analisis(analisis)
        return modo, analisis


@app.post("/api/vision/subir")
def analizar_foto_subida():
    """
    Analiza una foto propia: archivo subido (campo 'foto') o captura de la
    cámara web enviada como JSON {"imagen_base64": "data:image/...;base64,..."}.
    """
    contenido = None
    if "foto" in request.files:
        contenido = request.files["foto"].read()
    else:
        datos = request.get_json(silent=True) or {}
        texto_base64 = datos.get("imagen_base64", "")
        if "," in texto_base64:
            texto_base64 = texto_base64.split(",", 1)[1]
        try:
            contenido = base64.b64decode(texto_base64, validate=True) if texto_base64 else None
        except ValueError:
            return respuesta_error("La imagen en base64 no es válida.")

    if not contenido:
        return respuesta_error("No se recibió ninguna foto.")

    try:
        analisis = analizar_muestra(contenido)
    except ValueError as error:
        return respuesta_error(str(error))

    # La foto subida se muestra en la web para comparar: con la caja del
    # detector si se aisló la fruta, o tal cual si ya tenía fondo claro.
    if "imagen_original_base64" not in analisis:
        analisis["imagen_original_base64"] = base64.b64encode(contenido).decode("ascii")

    with candado_estado:
        estado_sistema["muestra_colocada"] = None
        estado_sistema["offset_tara_lab_g"] = 0.0
        estado_sistema["tara_aplicada"] = False
        lectura = estado_sistema["lectura_actual"]
        if estado_sistema["modo"] == MODO_LABORATORIO:
            # Sin patrón del dataset: estimamos un peso típico de la fruta
            # predicha y un gas acorde al estado visual.
            peso_tipico = {"Manzana": 170.0, "Banano": 130.0, "Naranja": 180.0}[analisis["fruta_predicha"]]
            gas_tipico = {"FRESCA": 1000, "MADURA": 2000, "PODRIDA": 3000}[analisis["estado_por_vision"]]
            gas = int(agregar_ruido(gas_tipico, gas_tipico * 0.03))
            lectura = {"peso_gramos": round(agregar_ruido(peso_tipico, 1.5), 1),
                       "gas_adc": gas, "voltaje_adc": adc_a_voltaje(gas)}
            registrar_lectura(lectura, MODO_LABORATORIO)
            estado_sistema["muestra_colocada"] = {
                "peso_patron_g": peso_tipico, "gas_esperado_adc": gas_tipico,
            }
            estado_sistema["ultima_lectura_lab"] = time.time()
        completar_diagnostico(analisis, lectura)
        guardar_nuevo_analisis(analisis)
        return jsonify({"ok": True, "analisis": analisis_publico(analisis)})


@app.post("/api/comando")
def encolar_comando():
    """Modo Wokwi: entrega el comando al ESP32 (MQTT al instante o cola HTTP).
    Modo Laboratorio: se aplica al gemelo virtual.
    Body: {"comando": "tara", "entregado_por_mqtt": false}"""
    datos = request.get_json(silent=True) or {}
    comando = str(datos.get("comando", "")).strip().lower()
    if comando not in COMANDOS_PERMITIDOS:
        return respuesta_error(
            f"Comando inválido. Permitidos: {', '.join(COMANDOS_PERMITIDOS)}."
        )

    with candado_estado:
        canal = ejecutar_comando_remoto(comando, bool(datos.get("entregado_por_mqtt")))
        return jsonify({
            "ok": True,
            "comando": comando,
            "descripcion": COMANDOS_PERMITIDOS[comando],
            "canal": canal,
            "cola_comandos": comandos_vigentes(),
            "esp32_conectado": wokwi_conectado(),
        })


# [OBJETIVO 5] Análisis de error cuantitativo (peso, fruta y estado).
@app.get("/api/analisis-error")
def calcular_analisis_error():
    """
    Análisis de error cuantitativo sobre las pruebas ejecutadas:
        - Error de peso: |medido - patrón| en gramos y en %.
        - Voltaje equivalente del ADC del sensor de gas.
        - Estimación nutricional por prueba.
        - Exactitud de fruta y de estado + matriz real vs. diagnosticado.
    """
    return jsonify({"ok": True, **resumir_pruebas()})


def resumir_pruebas():
    """Calcula el análisis de error de todas las pruebas registradas."""
    with candado_estado:
        pruebas = list(estado_sistema["registro_pruebas"])

    estados = ["FRESCA", "MADURA", "PODRIDA"]
    matriz_estados = [[0] * len(estados) for _ in estados]
    filas = []
    for prueba in pruebas:
        error_absoluto = abs(prueba["peso_medido_g"] - prueba["peso_patron_g"])
        error_porcentual = 100.0 * error_absoluto / prueba["peso_patron_g"]
        nutricion = estimar_nutricion(prueba["fruta_predicha"], prueba["peso_medido_g"])
        if prueba["estado_diagnosticado"] in estados:
            matriz_estados[estados.index(prueba["estado_real"])][
                estados.index(prueba["estado_diagnosticado"])] += 1
        filas.append({
            **prueba,
            "error_peso_g": round(error_absoluto, 2),
            "error_peso_porcentaje": round(error_porcentual, 2),
            "calorias_kcal": nutricion["calorias_kcal"],
            "azucares_g": nutricion["azucares_g"],
            "acierto_fruta": prueba["fruta_real"] == prueba["fruta_predicha"],
            "acierto_estado": prueba["estado_real"] == prueba["estado_diagnosticado"],
        })

    total = len(filas)

    def promedio(valores):
        return round(float(np.mean(valores)), 3) if valores else None

    resumen = {
        "total_pruebas": total,
        "error_medio_absoluto_peso_g": promedio([f["error_peso_g"] for f in filas]),
        "error_maximo_peso_g": round(max((f["error_peso_g"] for f in filas), default=0), 2) if total else None,
        "error_medio_peso_porcentaje": promedio([f["error_peso_porcentaje"] for f in filas]),
        "exactitud_fruta": promedio([1.0 if f["acierto_fruta"] else 0.0 for f in filas]),
        "exactitud_estado": promedio([1.0 if f["acierto_estado"] else 0.0 for f in filas]),
        "voltaje_medio_adc": promedio([f["voltaje_adc"] for f in filas]),
    }
    return {
        "resumen": resumen,
        "matriz_estados": {"etiquetas": estados, "valores": matriz_estados},
        "pruebas": filas,
    }


@app.get("/api/metricas")
def obtener_metricas():
    """Métricas reales del entrenamiento (para la pestaña de Sustentación)."""
    return jsonify({"ok": True, "metricas": metricas_modelo})


@app.get("/api/config")
def obtener_configuracion():
    """Datos para que la página se conecte al broker MQTT (tiempo real)."""
    return jsonify({"ok": True, "mqtt": canal_mqtt.configuracion_para_navegador()})


# ---------------------------------------------------------------------------
# Telegram: funciones que el bot usa para leer y controlar el sistema
# ---------------------------------------------------------------------------

def construir_reporte_actual():
    """Datos de la fruta que está sobre la báscula (o None si no hay peso).
    Llamar con candado_estado adquirido."""
    analisis = estado_sistema["ultimo_analisis"]
    lectura = estado_sistema["lectura_actual"]
    if not analisis or lectura["peso_gramos"] <= PESO_MINIMO_FRUTA_G:
        return None
    nutricion = estimar_nutricion(analisis["fruta_predicha"], lectura["peso_gramos"])
    muestra = analisis.get("muestra")
    return {
        "fruta": analisis["fruta_predicha"],
        "peso": lectura["peso_gramos"],
        "calorias": nutricion["calorias_kcal"],
        "azucares": nutricion["azucares_g"],
        "estado": estado_actual_diagnosticado(),
        "gas_adc": lectura["gas_adc"],
        "voltaje": lectura["voltaje_adc"],
        "manchas": analisis["porcentaje_manchas"],
        "moho": analisis["porcentaje_moho"],
        "confianza": analisis["confianza"] * 100,
        "modo": estado_sistema["modo"],
        "version": analisis["version"],
        "fruta_real": muestra["fruta"] if muestra else None,
        "estado_real": muestra["estado_real"] if muestra else None,
    }


def imagen_analisis_actual():
    """PNG (bytes) con el contorno y las manchas pintadas por OpenCV."""
    with candado_estado:
        analisis = estado_sistema["ultimo_analisis"]
        texto = analisis.get("imagen_anotada_base64") if analisis else None
    return base64.b64decode(texto) if texto else None


def estado_para_telegram():
    with candado_estado:
        analisis = estado_sistema["ultimo_analisis"]
        return {
            "modo": estado_sistema["modo"],
            "esp32_conectado": wokwi_conectado(),
            "canal_esp32": estado_sistema["canal_esp32"] or "—",
            "segundos_sync": time.time() - estado_sistema["ultima_sincronizacion_wokwi"],
            "lectura": dict(estado_sistema["lectura_actual"]),
            "estado": estado_actual_diagnosticado(),
            "fruta": analisis["fruta_predicha"] if analisis else None,
        }


def reporte_para_telegram():
    with candado_estado:
        return construir_reporte_actual()


def comando_desde_telegram(comando):
    if comando not in COMANDOS_PERMITIDOS:
        return False, "Comando inválido"
    with candado_estado:
        canal = ejecutar_comando_remoto(comando)
        conectado = wokwi_conectado()
    descripcion = COMANDOS_PERMITIDOS[comando]
    if canal == "MQTT":
        return True, f"{descripcion}: enviado al ESP32 al instante"
    if canal == "COLA_HTTP":
        return conectado, f"{descripcion}: en cola HTTP" + ("" if conectado else " (ESP32 desconectado)")
    return True, f"{descripcion}: aplicado en el laboratorio virtual"


def modo_desde_telegram(modo):
    with candado_estado:
        aplicar_modo(modo)


def resumen_para_telegram():
    return {
        "modelo": {
            "nombre": metricas_modelo.get("modelo", "MLP"),
            "exactitud": metricas_modelo["exactitud"],
            "fotos_prueba": metricas_modelo["datos"]["fotos_prueba"],
            "fotos_entrenamiento": metricas_modelo["datos"]["fotos_entrenamiento"],
            "entradas": metricas_modelo["arquitectura"]["entradas"],
        },
        "pruebas": resumir_pruebas()["resumen"],
    }


@app.get("/api/telegram/estado")
def estado_telegram():
    return jsonify({"ok": True, "telegram": bot_telegram.estado_bot()})


# [OBJETIVO 4] [CRITERIO 4] Reporte manual protegido con clave (compare_digest).
@app.post("/api/telegram/reporte")
def enviar_reporte_telegram():
    """
    Botón "Enviar reporte a Telegram" de la web.
    Si existe TELEGRAM_REPORT_KEY (recomendado en Render), la petición debe
    traer la cabecera X-Report-Key con esa clave: así nadie que encuentre la
    página pública puede llenar el chat de mensajes.
    """
    clave = os.getenv("TELEGRAM_REPORT_KEY", "")
    clave_recibida = request.headers.get("X-Report-Key", "")
    if clave and not compare_digest(clave_recibida.encode(), clave.encode()):
        return respuesta_error("Clave de reporte incorrecta.", 403)
    if not bot_telegram.configurado():
        return respuesta_error(
            "El bot de Telegram no está configurado en este servidor. En Render: tu servicio → Environment → "
            "agrega TELEGRAM_TOKEN y TELEGRAM_CHAT_ID (los de tu .env) y guarda. En local: archivo .env.", 503)
    with candado_estado:
        reporte = construir_reporte_actual()
    if not reporte:
        return respuesta_error("Coloca una fruta con peso sobre la báscula antes de enviar el reporte.")
    if not bot_telegram.enviar_reporte_manual(reporte, imagen_analisis_actual()):
        return respuesta_error("Telegram no confirmó el envío (revisa el token y la conexión).", 502)
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Vigilante: hilo de fondo que mantiene vivo el sistema aunque nadie tenga
# la página abierta (por ejemplo, si solo se usa el bot de Telegram).
# ---------------------------------------------------------------------------
vigilante = {
    "wokwi_conectado_antes": False,
    "clave_candidata": None,       # (versión de análisis, estado) observada
    "candidata_desde": 0.0,
    "ultima_clave_reportada": None,
}


def revisar_sistema():
    """
    Una vuelta del vigilante (cada 0,5 s):
      1. Modo Laboratorio: genera la lectura simulada de cada segundo.
      2. Detecta si el ESP32 se conectó o desconectó: avisa a Telegram y, al
         conectarse, activa solo el Modo IoT en Vivo.
      3. Reporte automático: si la fruta + estado se mantienen 2 s sin
         cambiar y aún no se reportaron, se manda el reporte con foto.
    """
    ahora = time.time()
    with candado_estado:
        if estado_sistema["modo"] == MODO_LABORATORIO and \
                ahora - estado_sistema["ultima_lectura_lab"] >= SEGUNDOS_ENTRE_LECTURAS_LAB:
            estado_sistema["ultima_lectura_lab"] = ahora
            registrar_lectura(simular_lectura_laboratorio(), MODO_LABORATORIO)

        conectado = wokwi_conectado()
        cambio_conexion = conectado != vigilante["wokwi_conectado_antes"]
        vigilante["wokwi_conectado_antes"] = conectado
        canal = estado_sistema["canal_esp32"] or "HTTP"
        if cambio_conexion and conectado and estado_sistema["modo"] != MODO_WOKWI:
            aplicar_modo(MODO_WOKWI)
            print(f"[SISTEMA] ESP32 detectado por {canal}: Modo IoT en Vivo activado.")
        elif cambio_conexion and not conectado and estado_sistema["modo"] == MODO_WOKWI:
            # Al cerrar Wokwi el panel no se queda en 0 g: el laboratorio
            # virtual sigue simulando peso y gas con la fruta colocada.
            aplicar_modo(MODO_LABORATORIO)
            print("[SISTEMA] ESP32 desconectado: se volvió al Modo Laboratorio Virtual 3D.")

        reporte = construir_reporte_actual()
        if estado_sistema["modo"] == MODO_WOKWI and not conectado:
            reporte = None

    if cambio_conexion:
        print(f"[SISTEMA] ESP32 {'CONECTADO' if conectado else 'DESCONECTADO'} ({canal})")
        bot_telegram.notificar_conexion_esp32(conectado, canal)

    if not reporte or reporte["estado"] not in ("FRESCA", "MADURA", "PODRIDA"):
        vigilante["clave_candidata"] = None
        return
    clave = (reporte["version"], reporte["estado"])
    if clave != vigilante["clave_candidata"]:
        vigilante["clave_candidata"] = clave
        vigilante["candidata_desde"] = ahora
        return
    estable = ahora - vigilante["candidata_desde"] >= SEGUNDOS_ESTABILIDAD_REPORTE
    if estable and clave != vigilante["ultima_clave_reportada"]:
        if bot_telegram.notificar_reporte(reporte, imagen_analisis_actual()):
            vigilante["ultima_clave_reportada"] = clave


def ciclo_vigilante():
    while True:
        try:
            revisar_sistema()
        except Exception as error:  # el vigilante nunca debe morir
            print(f"[VIGILANTE] Error: {error!r}")
        time.sleep(SEGUNDOS_CICLO_VIGILANTE)


# PID del proceso donde ya arrancaron los servicios. ¿Por qué el PID y no un
# simple True/False? En Render, gunicorn puede cargar la app en un proceso y
# luego COPIARLO (fork) para atender la web: los hilos no pasan a la copia.
# Con el PID, la copia detecta que le faltan y los arranca de nuevo.
_pid_servicios = None
_candado_servicios = Lock()


# [OBJETIVO GENERAL] Aquí se une todo: canal MQTT + bot de Telegram + vigilante.
def iniciar_servicios_de_fondo():
    """Arranca MQTT, el bot de Telegram y el vigilante (una sola vez)."""
    global _pid_servicios
    if os.getenv("NUTRIVISION_SIN_HILOS") == "1":
        return
    with _candado_servicios:
        if _pid_servicios == os.getpid():
            return
        _pid_servicios = os.getpid()
    print(f"[SISTEMA] Iniciando MQTT, bot de Telegram y vigilante (proceso {os.getpid()}).")
    canal_mqtt.iniciar_canal_mqtt(al_recibir_telemetria_mqtt, al_recibir_alerta_mqtt, al_cambiar_presencia_mqtt)
    bot_telegram.iniciar_bot({
        "obtener_estado": estado_para_telegram,
        "obtener_reporte": reporte_para_telegram,
        "obtener_imagen": imagen_analisis_actual,
        "obtener_resumen": resumen_para_telegram,
        "ejecutar_comando": comando_desde_telegram,
        "colocar_fruta_aleatoria": lambda: colocar_muestra(random.choice(muestras_dataset)),
        "cambiar_modo": modo_desde_telegram,
    })
    threading.Thread(target=ciclo_vigilante, name="vigilante", daemon=True).start()


@app.before_request
def asegurar_servicios_de_fondo():
    """Los servicios arrancan con la primera petición, DENTRO del proceso que
    atiende la web (en Render, el healthcheck /api/metricas la hace solo).
    Después de la primera vez, esta comprobación no cuesta nada."""
    if _pid_servicios != os.getpid():
        iniciar_servicios_de_fondo()


if __name__ == "__main__":
    iniciar_servicios_de_fondo()
    puerto = int(os.environ.get("PORT", 5050))
    app.run(host="0.0.0.0", port=puerto, debug=False, threaded=True)
