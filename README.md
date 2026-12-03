# NutriVision IoT: báscula inteligente para frutas

**Universidad Tecnológica de Pereira · Laboratorio de Electrónica Digital**
Autores: Juan Camilo Gómez Legarda · Julián Andrés Guapacha Rozo
Docente: Leonardo Tafur Correales

Prototipo IoT que **reconoce la fruta** (manzana, banano o naranja), **mide su peso** (celda de carga + HX711), **lee el gas** que libera al madurar (MQ-135), **calcula calorías y azúcares**, decide si está **FRESCA, MADURA o PODRIDA** y **avisa por Telegram**.
El ESP32 corre simulado en **Wokwi** y se comunica en tiempo real (MQTT, con respaldo HTTP) con un servidor **Flask** desplegado en **Render**, que ejecuta la visión artificial y la red neuronal.

---

## 1. Estructura del proyecto

```
proyecto de lab digital/
│
├── README.md                  ← este archivo (mapa del proyecto)
│
├── firmware/                  ── ESP32 (Wokwi) ─────────────────────────────
│   ├── nutrivision_wokwi.ino  firmware del ESP32 (C++ / Arduino)
│   ├── diagram.json           circuito de Wokwi (conexiones)
│   ├── libraries.txt          librerías que instala Wokwi
│   ├── diagrama_flujo_final.mmd  diagrama de flujo (Mermaid)
│   └── README_WOKWI.md        circuito documentado, pines y cómo simularlo
│
├── app.py                     ── Servidor (Python / Flask) ───────────────────
├── reglas_estado.py           reglas FRESCA / MADURA / PODRIDA (única fuente)
├── canal_mqtt.py              canal en tiempo real con el ESP32
├── bot_telegram.py            bot de Telegram (alertas y comandos)
│
├── motor_vision.py            ── Visión artificial e IA ───────────────────
├── extractor_cnn.py           MobileNetV2 (transfer learning)
├── aislador_fruta.py          aísla la fruta del fondo en fotos reales (YOLOX + GrabCut)
├── entrenar_modelo.py         entrena la red neuronal (MLPClassifier)
├── preparar_dataset.py        selecciona y etiqueta las 105 fotos de prueba
├── modelo_frutas.joblib       red neuronal ya entrenada
├── metricas_modelo.json       métricas reales del entrenamiento
├── datos_dataset.json         etiquetas de las 105 fotos de prueba
├── modelos/mobilenetv2.onnx   red preentrenada (ImageNet)
├── modelos/yolox_coco.onnx    detector de objetos preentrenado (COCO)
│
├── templates/index.html       ── Interfaz web ───────────────────────────────
├── static/js/app.js           lógica de la página
├── static/js/gemelo3d.js      gemelo digital 3D (Three.js)
├── static/js/graficas.js      gráficas en tiempo real (Chart.js)
├── static/css/estilos.css     estilos
├── static/dataset/            105 fotos de la galería
│
├── requirements.txt           ── Despliegue en Render ──────────────────────
├── Procfile / render.yaml
├── .env.example               plantilla de variables (TELEGRAM_TOKEN, ...)
│
└── docs/                      documentos (no se suben a GitHub)
    ├── entregas_universidad/  propuesta, capítulo 2 y capítulos 3-4 (.docx)
    └── sustentacion/          guion de la sustentación y guía del código
```

## 2. Cómo encontrar los objetivos y criterios en el código

Cada parte importante del código tiene una **etiqueta en un comentario**. En VS Code:
**Ctrl + Shift + F** (Mac: **Cmd + Shift + F**) y escribir, por ejemplo, `[OBJETIVO 3]` o `[CRITERIO 6]`.
Aparecen todos los archivos y líneas donde se cumple ese objetivo o se aplicó ese criterio.

### Objetivos específicos → código

| Etiqueta | Objetivo | Dónde se ve en el código |
|---|---|---|
| `[OBJETIVO 1]` | Diseñar y simular en Wokwi el circuito: HX711, MQ-135 (potenciómetro), OLED, LED RGB y buzzer, con las adaptaciones eléctricas documentadas | `firmware/diagram.json`, sección 2 PINES de `nutrivision_wokwi.ino`, `leerSensores()` |
| `[OBJETIVO 2]` | Visión artificial: MobileNetV2 + comité de redes MLP; OpenCV mide manchas y moho | `motor_vision.py` → `analizar_imagen()`; `entrenar_modelo.py` → `crear_modelo()`; `app.py` → `analizar_muestra()` |
| `[OBJETIVO 3]` | Firmware no bloqueante + comunicación bidireccional (MQTT + HTTP) + nutrición + estado + OLED/LED/buzzer | `.ino` → `loop()`, `calcularNutrientesYEstado()`, `clasificarEstado()`; `app.py` → `sincronizar_esp32()`; `canal_mqtt.py` |
| `[OBJETIVO 4]` | Bot de Telegram con credenciales en variables de entorno, alertas y comandos | `bot_telegram.py` → `notificar_alerta_esp32()`, `_procesar_comando()`; `.ino` → `publicarAlertaMqtt()` |
| `[OBJETIVO 5]` | Validación: pruebas de escritorio, Wokwi, gemelo 3D y pruebas con fotos no vistas | `entrenar_modelo.py` → `main()`; `app.py` → `/api/analisis-error`; `gemelo3d.js`; `metricas_modelo.json` |
| `[OBJETIVO GENERAL]` | Unir todo en una báscula inteligente | `app.py` → `iniciar_servicios_de_fondo()` |

### Criterios de diseño → código

| Etiqueta | Criterio de diseño | Por qué | Dónde |
|---|---|---|---|
| `[CRITERIO 1]` | Sensor de gas en **ADC1** (GPIO34) | El ADC2 del ESP32 lo usa el Wi-Fi y falla con Wi-Fi activo | `.ino` → `PIN_MQ135_AO` |
| `[CRITERIO 2]` | **Arquitectura híbrida**: la visión corre en el servidor | MobileNetV2 pesa ~14 MB y el ESP32 tiene 520 KB de SRAM; el ESP32 solo recibe 3 datos | `app.py` → `analizar_muestra()`, `guardar_nuevo_analisis()` |
| `[CRITERIO 3]` | **Temporización no bloqueante** con `millis()` | El loop nunca se congela: sensores 100 ms, OLED 250 ms, MQTT y HTTP con sus propios tiempos | `.ino` → `tocaEjecutar()`, `agregarMuestraPeso()`, `loop()` |
| `[CRITERIO 4]` | **Credenciales en variables de entorno** | El token de Telegram nunca queda en el código ni en GitHub | `bot_telegram.py` → `configurado()`, `render.yaml`, `.env.example` |
| `[CRITERIO 5]` | **Manchas y moho por separado** | El moho, aunque sea poco, ya hace la fruta no apta | `motor_vision.py` → `calcular_mascara_manchas()`, `calcular_mascara_moho()` |
| `[CRITERIO 6]` | **Fusión de sensores** con criterio conservador | Ningún sensor solo es concluyente: basta que uno supere su límite | `reglas_estado.py` → `diagnosticar_estado()`; `.ino` → `clasificarEstado()` |
| `[CRITERIO 7]` | **MQTT** + respaldo **HTTP** + respaldo **serial** | MQTT tarda ~0,2 s; si cae el broker, HTTP; si no hay servidor, el monitor serial. La página también publica la fruta por MQTT, así la OLED coincide aunque el servidor falle | `canal_mqtt.py`; `app.js` → `publicarVisionMqtt()`; `.ino` → `mantenerMqtt()` |
| `[CRITERIO 8]` | **Reglas en un solo lugar** | Firmware y servidor usan los mismos umbrales: no se desincronizan | `reglas_estado.py` ↔ sección 3 del `.ino` |
| `[CRITERIO 9]` | **Control de fuga de datos** | Las fotos de prueba nunca se usan para entrenar: la exactitud es honesta | `entrenar_modelo.py` → `cargar_datos_entrenamiento()` |
| `[CRITERIO 10]` | **Una alerta por evento** (antispam) | Evita llenar Telegram de mensajes mientras la fruta sigue en la báscula | `.ino` → `calcularNutrientesYEstado()` |
| `[CRITERIO 11]` | **Transfer learning** + comité de 5 redes | Pasó de 95,24 % (v1) a 100 % (v3) en 105 fotos no vistas | `extractor_cnn.py`, `entrenar_modelo.py` → `crear_modelo()` |
| `[CRITERIO 12]` | **Adaptaciones eléctricas** para el hardware real | Divisor 10 kΩ/18 kΩ (5 V → 3,21 V), 220 Ω en el LED, 2N2222 en el buzzer | `.ino` → sección 2 PINES |
| `[CRITERIO 13]` | **Aislar la fruta antes de analizar** fotos reales (YOLOX + GrabCut) | El modelo se entrenó con fondo blanco; con fondo ruidoso todo salía PODRIDA (cambio de dominio) | `aislador_fruta.py` → `aislar_fruta()`; `app.py` → `analizar_muestra()` |

## 3. Cómo ejecutarlo

**En local**
```bash
.venv/bin/python app.py          # abre http://localhost:5050
```
**Entrenar de nuevo la red** (opcional; necesita `dataset_crudo/` de Kaggle)
```bash
.venv/bin/python preparar_dataset.py
.venv/bin/python entrenar_modelo.py
```
**En Render:** `render.yaml` crea el servicio; las variables `TELEGRAM_TOKEN` y `TELEGRAM_CHAT_ID` se escriben en *Environment*.
**En Wokwi:** ver [`firmware/README_WOKWI.md`](firmware/README_WOKWI.md).

## 4. Resultados principales

| Métrica | Valor |
|---|---|
| Exactitud de la fruta (105 fotos no vistas) | **100 %** (v1: 95,24 % · v2: 97,14 %) |
| Exactitud del estado (FRESCA / MADURA / PODRIDA) | **100 %** en el dataset de prueba |
| Fotos de entrenamiento | 17 253 (686 excluidas por fuga de datos y 100 por ser fotos gemelas) |
| Fotos con fondo ruidoso (420 sintéticas) | fruta **97,4 %** · estado **93,8 %** (sin aislar: 31 % · 15 %) |
| Latencia de un comando (MQTT) | ~0,2 s (antes con HTTP: 2–3 s) |

Las cifras salen de `metricas_modelo.json`, generado por `entrenar_modelo.py`.
