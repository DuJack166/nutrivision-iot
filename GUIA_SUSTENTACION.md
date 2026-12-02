# Guía de sustentación: NutriVision IoT

**Autores:** Juan Camilo Gómez Legarda · Julián Andrés Guapacha Rozo
**Universidad Tecnológica de Pereira**, Laboratorio de Electrónica Digital. **Docente:** Leonardo Tafur Correales

Esta guía explica con palabras sencillas qué hace cada archivo y cada función, para defender el código con seguridad. Al final hay respuestas cortas a las preguntas más probables del docente.

---

## 1. La idea en 30 segundos

NutriVision es una **báscula inteligente**:

1. Una **cámara** toma la foto de la fruta. En la computadora, **OpenCV** separa la fruta del fondo y mide qué porcentaje de la cáscara tiene manchas.
2. Una **red neuronal liviana** (`MLPClassifier`) reconoce si es **Manzana, Banano o Naranja**.
3. El **ESP32** pesa la fruta (celda de carga + HX711) y lee el sensor de gases **MQ-135**.
4. Con la fruta, el peso, las manchas y el gas se calculan las **calorías**, los **azúcares** y el **estado**: FRESCA, MADURA o SOBREMADURA.
5. El resultado se muestra en la **pantalla OLED**, en el **LED RGB**, en el **buzzer**, en la **página web (gemelo digital 3D)** y, si la fruta está sobremadura, se envía una **alerta a Telegram**.

```
 Cámara/foto ──► OpenCV + red neuronal (PC / Render) ◄──HTTP REST──► ESP32 (Wokwi)
                         │                                              │
                   Página web 3D                         OLED · LED · buzzer · Telegram
```

---

## 2. Mapa de archivos

| Archivo | Qué es | En una frase |
|---|---|---|
| `motor_vision.py` | Visión artificial | Separa la fruta del fondo, mide manchas y extrae 223 números para la red (color, cáscara sana, forma, textura y bordes). |
| `preparar_dataset.py` | Preparación de datos | Elige 135 fotos balanceadas (15 por fruta y estado) según su % real de manchas. |
| `reglas_estado.py` | Reglas de diagnóstico | Umbrales de gas y manchas (FRESCA / MADURA / SOBREMADURA) que usan el servidor y el entrenamiento; el firmware los copia. |
| `entrenar_modelo.py` | Entrenamiento | Entrena la red neuronal y mide su exactitud con fotos que nunca vio. |
| `modelo_frutas.joblib` | Modelo entrenado | La red neuronal guardada, lista para usar. |
| `metricas_modelo.json` | Resultados | Exactitud, precisión por fruta, matriz de confusión y errores. |
| `datos_dataset.json` | Metadatos | Fruta, estado real, peso patrón y gas esperado de cada una de las 135 fotos. |
| `app.py` | Servidor Flask | El "cerebro central": une visión, red neuronal, ESP32, bot de Telegram y página web. |
| `canal_mqtt.py` | Tiempo real | Conecta el servidor al broker MQTT: recibe la telemetría del ESP32 y le envía visión y comandos en ~0,2 s. |
| `bot_telegram.py` | Bot de Telegram | `@NutriVisionUTP_bot`: responde comandos, manda reportes con foto, alertas, recordatorios y controla el ESP32 desde el celular. |
| `.env` / `.env.example` | Secretos | Token y chat de Telegram (el `.env` NO se sube a GitHub). |
| `templates/index.html` | Página web | Estructura de la interfaz (pestañas, paneles, botones). |
| `static/css/estilos.css` | Estilos | Colores, tamaños y diseño adaptable. |
| `static/js/app.js` | Lógica web | Consulta el servidor cada segundo, recibe la telemetría del ESP32 por MQTT al instante, pinta datos y hace sonar el buzzer del navegador. |
| `static/vendor/mqtt.min.js` | Librería MQTT.js | Permite que el navegador hable con el broker por WebSocket seguro (wss). |
| `static/js/gemelo3d.js` | Gemelo digital | Réplica 3D del prototipo con Three.js: la fruta se ve según su estado y el gas viaja de la fruta al MQ-135. |
| `static/js/graficas.js` | Gráficas | Historial de peso y gas con Chart.js. |
| `firmware/nutrivision_wokwi.ino` | Firmware ESP32 | Lee sensores sin bloquear, publica por MQTT (respaldo HTTP) y controla OLED, LED, buzzer y la alerta. |
| `firmware/diagram.json` | Circuito Wokwi | Conexiones del ESP32 con todos los módulos. |
| `firmware/libraries.txt` | Librerías Wokwi | Lista de librerías que Wokwi debe instalar. |
| `firmware/diagrama_flujo_final.mmd` | Diagrama de flujo | Flujo del firmware en Mermaid (se importa en Draw.io). |
| `requirements.txt`, `Procfile`, `render.yaml`, `.python-version` | Despliegue | Lo que Render necesita para publicar el servidor. |

---

## 3. Visión artificial (`motor_vision.py`)

### ¿Por qué HSV y no RGB?
En HSV el color se separa en tres ideas fáciles de explicar:
- **H (matiz):** qué color es (rojo, amarillo, naranja…).
- **S (saturación):** qué tan intenso es.
- **V (brillo):** qué tan claro u oscuro es.

Así podemos escribir reglas claras, por ejemplo: *"el fondo blanco tiene poca saturación y mucho brillo"* o *"una mancha es oscura o marrón"*. En RGB esas reglas serían mucho más difíciles.

### Funciones, en orden de uso

| Función | Qué hace y por qué |
|---|---|
| `cargar_imagen_bgr` | Lee la foto (archivo o bytes de la web). Si es PNG con transparencia, la pega sobre fondo blanco para que lo transparente no parezca mancha negra. |
| `redimensionar_para_analisis` | Reduce la foto a máx. 400 px: el análisis es más rápido y todas las fotos quedan a escala parecida. |
| `estimar_brillo_fondo` | Mide el brillo típico del fondo en los bordes de la foto, así funciona con fondo blanco puro o gris claro. |
| `calcular_mapa_textura` | Calcula la rugosidad de cada zona. El fondo es liso; la cáscara y el moho son rugosos. |
| `eliminar_relleno_negro` | Quita las esquinas negras de fotos rotadas que tocan el borde: no son fruta. |
| `segmentar_fruta` | Marca como fruta lo que tiene color, es más oscuro que el fondo o tiene textura. Luego limpia el ruido con **apertura** y tapa huecos con **cierre** morfológico. |
| `detectar_pudricion_profunda` | Busca **huecos podridos**: un núcleo casi negro en el interior de la fruta (no en el borde, donde están la sombra y el tallo) y crece hacia el halo oscuro que lo rodea. El brillo se mide **relativo** a la propia fruta. Una manzana con un hueco negro pasó de ~5 % a ~21 % de manchas sin inflar las frescas. |
| `calcular_mascara_manchas` | Dentro de la fruta busca cuatro tipos de deterioro: **oscuro** (podredumbre), **marrón** (amarillo/naranja que perdió brillo), **moho** (blanco o gris, rugoso) y **pudrición profunda**. |
| `calcular_porcentaje_manchas` | `% manchas = 100 × píxeles de mancha / píxeles de fruta`. |
| `extraer_caracteristicas` | Arma el vector de **44 números** que "ve" la red: histogramas de H (18), S (8) y V (8), medias y desviaciones de H, S y V, relación de aspecto, solidez, fracción de área y % de manchas. |
| `generar_imagen_anotada_base64` | Dibuja el contorno verde y las manchas en rojo, y devuelve la imagen como texto base64 para mostrarla en la web. |
| `calcular_firma_visual` / `son_fotos_duplicadas` | "Huella" de la fruta recortada (32×32 en gris). Si dos fotos se parecen con correlación ≥ 0,955 (incluso volteadas) son la misma fruta: Kaggle repite fotos con otro nombre. |
| `analizar_imagen` | Función principal: llama a todas las anteriores y devuelve un diccionario con el resultado. |

**¿Por qué la relación de aspecto y la solidez?** El banano es **alargado** (aspecto lejos de 1) y **curvo** (solidez menor). Manzana y naranja son casi redondas. Son características de forma que cualquiera entiende.

---

## 4. La red neuronal (`entrenar_modelo.py`), versión 2

- **Modelo:** un **comité de 5 `MLPClassifier`** de scikit-learn (perceptrones multicapa) que **votan**: cada red da sus probabilidades y se promedian (`VotingClassifier` con voto suave).
- **Arquitectura de cada red:** 223 entradas → 128 neuronas → 64 neuronas → 3 salidas (Manzana, Banano, Naranja). Activación **ReLU**, regularización `alpha = 1.0`.
- **Antes de la red:** `StandardScaler` pone todas las características en la misma escala (media 0, desviación 1).
- **`early_stopping`:** cada red se detiene cuando deja de mejorar en una validación interna (22 a 46 épocas) para evitar **sobreajuste**.
- **Datos:** 800 fotos por carpeta de `train` + **1 copia aumentada** de cada una = **9 564 ejemplos**. Prueba con **135 fotos** que nunca vio.

### ¿Qué se mejoró y por qué? (el problema "la naranja sale como banano")
La versión 1 (44 características de color promedio, una sola red) confundía **naranjas podridas con bananos**: al pudrirse, toda la cáscara se vuelve café y los promedios de color se parecen. Se agregaron 4 bloques de características en `motor_vision.py`:

| Bloque | Números | Qué pregunta responde |
|---|---|---|
| A. Color general (el original) | 44 | ¿De qué colores es la fruta? ¿Es alargada? |
| B. Color de la **cáscara sana** | 29 | ¿De qué color era la parte que NO tiene manchas? (la naranja sigue siendo naranja ahí). Usa el matiz como **ángulo** (seno y coseno, porque el rojo está en 0 y en 179) y el espacio **Lab**. |
| C. Forma | 3 | Circularidad (4π·área/perímetro²), extensión y excentricidad de la elipse: redonda vs. alargada. |
| D. Textura | 3 | Rugosidad interior y laplaciano: la naranja tiene poros, la manzana es lisa. |
| E. Histograma de bordes (HOG) | 144 | En celdas de 16×16 px se cuenta hacia dónde van los bordes: la **silueta** de la fruta aunque el color engañe. |

Y en `entrenar_modelo.py`:
- **Aumento de datos** (`crear_copia_aumentada`): cada foto se repite con otro brillo, otro balance de blancos, un desenfoque leve y un giro. Así la red no depende de la luz de Kaggle y funciona mejor con fotos del celular o la cámara web.
- **Comité de 5 redes**: cada una arranca con pesos distintos y se equivoca en casos distintos; el promedio es más estable.

### Funciones

| Función | Qué hace |
|---|---|
| `obtener_nombre_base` | Quita el prefijo de aumento: `rotated_by_15_Screen Shot X.png` → `Screen Shot X.png`. |
| `obtener_fotos_base_de_prueba` / `obtener_firmas_de_prueba` | Nombre base y huella visual de las 135 fotos de prueba. |
| `agrupar_por_foto_base` / `elegir_representante` / `es_gemela_de_prueba` | Detectan si una foto de train es la **misma fruta** que una de prueba aunque tenga otro nombre. |
| `crear_copia_aumentada` | Genera la copia "fotografiada distinto" (luz, color de cámara, desenfoque, giro). |
| `cargar_datos_entrenamiento` | 800 fotos por carpeta + su copia aumentada, **excluyendo variantes y gemelas de las fotos de prueba**. |
| `cargar_datos_prueba` | Carga las 135 fotos con su etiqueta real, % de manchas y gas esperado. |
| `evaluar_estados` | Acierto de **estado** con las reglas de `reglas_estado.py` usando la fruta **predicha**. |
| `crear_red_neuronal` / `crear_modelo` | Una red MLP / el Pipeline StandardScaler + comité de 5 redes. |
| `main` | Entrena, evalúa, guarda `modelo_frutas.joblib` y `metricas_modelo.json`. |

### Resultados reales (135 fotos no vistas)

| | Versión 1 | **Versión 2** |
|---|---|---|
| Exactitud de fruta | 90,37 % (122/135) | **94,07 % (127/135)** |
| Naranja confundida con banano | 3 | **0** |
| Manzana confundida con banano | 3 | **0** |
| Precisión del banano | 0,882 | **1,000** |
| Fruta en SOBREMADURA | 77,8 % | **86,7 %** |
| Estado solo con cámara | 99,26 % | **100 %** |

Prueba de robustez (mismas 135 fotos alteradas a propósito): con la foto **más oscura**, la v1 bajaba a 81,5 % y la v2 se mantiene en **93,3 %**; con luz cálida, 86,7 % → **90,4 %**; girada 90°, 90,4 % → **93,3 %**.

- **Error que queda:** 8 casos, todos **manzana ↔ naranja podridas** (las dos son redondas y cafés al pudrirse). Ninguna fruta redonda sale ya como banano.
- **Ojo con el estado al 100 %:** las fotos se eligieron con rangos de manchas que dejan margen frente a esos mismos umbrales; mide la **coherencia** del sistema, no una validación independiente.

### Hallazgo 1: fuga de datos en el dataset de Kaggle
Kaggle separó `train` y `test` **después** de crear copias rotadas, volteadas, con ruido o desplazadas de cada foto. Por eso **cada foto de test tenía su original o una copia dentro de train**. Además, Kaggle **repite algunas fotos con otro nombre de archivo**.

**Solución:** excluimos de train **893 variantes** (mismo nombre base) y **168 gemelas visuales** (misma fruta con otro nombre) de las fotos de prueba.

> Frase para la sustentación: *"Validamos que train y test fueran realmente independientes, incluso detectando fotos repetidas con otro nombre. Preferimos reportar la cifra honesta."*

---

## 5. Preparación del dataset (`preparar_dataset.py`)

**Galería balanceada:** 3 frutas × 3 estados × 15 fotos = **135 fotos**. El estado sale del **% real de manchas**, con margen frente a los umbrales del firmware:

| Estado | Carpeta Kaggle | Manzana y Naranja | Banano |
|---|---|---|---|
| FRESCA | `fresh` | < 12 % | < 12 % |
| MADURA | `rotten` | 15 % a 33 % | 15 % a 48 % |
| SOBREMADURA | `rotten` | ≥ 38 % | ≥ 56 % |

Antes las podridas se partían "a ciegas" por la mediana y un banano con 51 % quedaba como MADURA y una manzana con 11 % también.

**¿De dónde salen?** Primero `test` (originales y copias volteadas, nunca rotadas ni con ruido, solo fondo claro, sin repetir la misma fruta). Si `test` no alcanza, se completa con `train` y esas fotos se **sacan del entrenamiento**. Pasó en dos casos: el dataset casi no tiene bananos podridos con manchas moderadas (7 de 15 vienen de train) ni naranjas muy podridas con fondo claro (11 de 15).

| Función | Qué hace |
|---|---|
| `obtener_nombre_base` | Quita el prefijo de aumento del nombre. |
| `es_foto_limpia` | Original o volteada: sin esquinas negras ni ruido artificial. |
| `tiene_fondo_claro` | Al menos 90 % del borde de la foto es claro y sin color (como el plato de la báscula). |
| `listar_candidatas` | Ordena las candidatas: test originales → test volteadas → train originales → train volteadas (semilla fija 42). |
| `seleccionar_fotos` | Se queda con las primeras 15 con segmentación válida, fondo claro, manchas dentro del rango y que no repitan una fruta ya elegida. |
| `guardar_foto_redimensionada` | Guarda la foto a máx. 400 px en `static/dataset/`. |
| `main` | Repite para las 9 combinaciones fruta-estado, asigna peso patrón y gas esperado y escribe `datos_dataset.json`. |

**Peso patrón y gas esperado** son valores de referencia para simular la báscula y el MQ-135:
- **Peso:** Manzana 140–200 g, Banano 110–150 g, Naranja 150–210 g.
- **Gas:** FRESCA 600–1400, MADURA 1600–2400, SOBREMADURA 2600–3600. Coherente con los umbrales del firmware.

---

## 6. Reglas de estado (`reglas_estado.py`, iguales en el firmware)

```
Si peso ≤ 10 g                                    → ESPERA       (LED azul)
Si gas < 1500  Y manchas < 15 %                   → FRESCA       (LED verde,    1 pitido 1200 Hz, 120 ms)
Si gas < 2500  Y manchas < 35 % (banano: 52 %)    → MADURA       (LED amarillo, 1 pitido 1500 Hz, 150 ms)
En otro caso                                      → SOBREMADURA  (LED rojo,     1 pitido 2000 Hz, 250 ms, solo al entrar + Telegram)
```

**¿Por qué "Y"?** Basta con que **un** indicador supere su límite para subir el nivel de alerta. Es un criterio **conservador**: preferimos avisar de más que de menos.

**¿Por qué el banano tiene 52 %?** Su cáscara se llena de pecas marrones al madurar: un banano maduro, aún comestible, puede tener 40-50 % de cáscara manchada. En el dataset, los bananos podridos **más leves** ya tienen 20-48 % de manchas. Con el límite fijo de 35 % todos se diagnosticaban SOBREMADURA. El servidor y el firmware usan la **fruta detectada** para elegir el límite.

**Nutrición:** `cantidad = (peso / 100) × valor por 100 g` (USDA):
- Manzana: 52 kcal / 10,4 g de azúcar.
- Banano: 89 kcal / 12,2 g.
- Naranja: 47 kcal / 9,4 g.

Es una **estimación de la porción**, no una medición química.

### El gemelo 3D refleja el estado (`gemelo3d.js`)
- **Frutas:** `crearTexturaCascara` pinta la cáscara según fruta y estado (`PALETAS_CASCARA`, `ESTILOS_MANCHA`). FRESCA se ve limpia y brillante; MADURA tiene pecas marrones moderadas; SOBREMADURA se oscurece con manchas marrón-negro densas (moho en la naranja) y `arrugarGeometria` arruga la piel. La cantidad de manchas sale del **% real de OpenCV** (`calcularCobertura`).
- **MQ-135:** el cabezal está inclinado unos 30° hacia el plato. Las partículas **nacen en la fruta** y viajan por una curva de Bézier hasta la rejilla (`reiniciarParticula`, `animarGas`). Más `gas_adc` = más partículas, más rápidas y de color más cálido.

---

## 7. El servidor (`app.py`)

### Dos modos de operación
- **Modo IoT en Vivo (Wokwi):** el ESP32 real (simulado en Wokwi) manda peso y gas.
- **Modo Laboratorio Virtual 3D:** respaldo sin ESP32. El servidor **simula** peso (patrón ± 1,5 g) y gas (esperado ± 3 %) con ruido gaussiano. El ruido nunca cruza un umbral, para que el LED no parpadee sin motivo.

### Funciones de negocio

| Función | Qué hace |
|---|---|
| `cargar_recursos` | Al iniciar carga el modelo, los metadatos y las métricas (una sola vez). |
| `adc_a_voltaje` | `voltaje = ADC × 3,3 / 4095`. |
| `diagnosticar_estado` | Aplica las reglas de la sección 6 (vive en `reglas_estado.py`). |
| `diagnosticar_estado_solo_vision` | Estado usando solo manchas (para mostrar cuánto aporta la cámara sola). |
| `estimar_nutricion` | Calorías y azúcares de la porción. |
| `predecir_fruta` | Pasa las 44 características por la red y devuelve fruta + probabilidades. |
| `wokwi_conectado` | `CONECTADO` si el ESP32 sincronizó hace menos de 12 s (el ESP32 envía cada 2 s y espera hasta 8 s la respuesta). |
| `comandos_vigentes` | Borra comandos con más de 10 s sin entregar, para que el ESP32 no haga una tara "sorpresa" al reconectarse. |
| `simular_lectura_laboratorio` | Genera peso y gas simulados en el Modo Laboratorio. |
| `registrar_lectura` | Guarda la lectura actual y la agrega al historial de las gráficas. |
| `estado_actual_diagnosticado` | Estado con el peso en vivo (incluye `ESPERA` y `TARA APLICADA`). |
| `aplicar_lectura_en_vivo` | Recalcula calorías, azúcares y estado con el peso actual: tras una tara, el panel muestra 0,0 kcal. |
| `analizar_muestra` | Corre visión + red neuronal y compara con la etiqueta real (ACIERTO/ERROR). |
| `completar_diagnostico` | Agrega estado, nutrición y veredicto usando una lectura. |
| `registrar_prueba` | Guarda cada prueba para el análisis de error. |
| `analisis_publico` / `guardar_nuevo_analisis` | Preparan el análisis para el navegador. Las imágenes solo se envían cuando hay un análisis nuevo (ahorro de ~200 KB por segundo). |

### Endpoints (API REST)

| Método y ruta | Para qué |
|---|---|
| `POST /api/esp32/sincronizar` | Canal HTTP de **respaldo** con el ESP32 (ver sección 8). |
| `GET /api/estado` | La web lo consulta cada segundo: lecturas, conexión, historial y último análisis. |
| `POST /api/modo` | Cambia entre `WOKWI` y `LABORATORIO`. |
| `GET /api/dataset` | Las 135 muestras para la galería. |
| `POST /api/dataset/seleccionar` | Coloca una muestra (por `id` o aleatoria) y la analiza de verdad. |
| `POST /api/vision/subir` | Analiza una foto subida o capturada con la cámara web. |
| `POST /api/comando` | Envía `tara`, `buzzer`, `probar_led` o `reiniciar_alerta` al ESP32. |
| `GET /api/analisis-error` | Error de peso (g y %), voltaje, nutrición y matriz de estados de las pruebas hechas. |
| `GET /api/metricas` | Métricas del entrenamiento para la pestaña de Sustentación. |
| `GET /api/config` | Dirección del broker MQTT y temas, para que la página se conecte en tiempo real. |
| `GET /api/telegram/estado` | Estado del bot (activo, mensajes enviados, recordatorios). |
| `POST /api/telegram/reporte` | Botón "Enviar reporte a Telegram" (protegido con `TELEGRAM_REPORT_KEY` en Render). |

---

## 8. Comunicación en tiempo real: MQTT (con respaldo HTTP)

**Antes:** el ESP32 preguntaba al servidor cada 2 s por HTTPS. Cada pregunta a Render tardaba ~1 s y bloqueaba el ESP32, así que un botón de la web tardaba **2 a 3 s** en verse en Wokwi.

**Ahora: MQTT.** Funciona como un grupo de chat con **temas**: cualquiera **publica** en un tema y el **broker** (`broker.hivemq.com`, público) se lo reenvía **al instante** a todos los **suscritos**. La conexión queda abierta: no hay que preguntar.

```
                 ┌──────────── broker.hivemq.com ────────────┐
 ESP32 (Wokwi) ──┤ .../telemetria  (peso, gas, estado, ~5/s) ├──► servidor Flask y navegador
 ESP32 ◄─────────┤ .../vision      (fruta y % de manchas)    ├─── servidor (al analizar una foto)
 ESP32 ◄─────────┤ .../comandos    (tara, buzzer, led...)    ├─── navegador o bot de Telegram
 bot ◄───────────┤ .../alertas     (SOBREMADURA)             ├─── ESP32
 todos ◄─────────┤ .../presencia   ("online" / "offline")    ├─── ESP32 (y el broker si se cae)
                 └───────────────────────────────────────────┘
```

**Latencias medidas en local:**

| Acción | Antes (HTTP) | Ahora (MQTT) |
|---|---|---|
| Colocar fruta en la web → OLED del ESP32 | 2–3 s | **0,22 s** |
| Mover el potenciómetro en Wokwi → la web | 2–3 s | **0,23 s** |
| Botón de comando → ESP32 | 2–3 s | **0,19 s** |
| Detener Wokwi → web dice DESCONECTADO | 12 s | **0,2 s** |

- **Conceptos clave para explicar:**
  - **Mensaje retenido** (`retain`): el broker guarda el último mensaje de `vision`; si el ESP32 se conecta tarde, lo recibe igual.
  - **Última voluntad (LWT):** al conectarse, el ESP32 le deja al broker un mensaje `"offline"`. Si el ESP32 se cae sin despedirse, el broker lo publica por él.
  - **QoS 1:** el broker confirma la entrega (al menos una vez).
  - **El navegador también se suscribe** (MQTT.js por WebSocket seguro `wss://…:8884`), por eso las lecturas se pintan sin esperar al servidor.
  - **Comandos sin duplicar:** el navegador publica el comando y avisa al servidor con `entregado_por_mqtt: true`, así el servidor no lo repite.
- **Prefijo de temas** `utp/nutrivision-iot/gomez-guapacha`: el broker es público, el prefijo es nuestro "nombre de canal". Debe ser igual en el firmware (`PREFIJO_MQTT`) y en el servidor (`MQTT_PREFIJO`).
- **Respaldo HTTP:** si el broker no responde, el ESP32 vuelve al método anterior (`POST /api/esp32/sincronizar` cada 2 s, se prueba con `curl`):

```
ESP32  ──POST /api/esp32/sincronizar──►  Servidor Flask
{ "peso_gramos": 182.4, "gas_adc": 1350, "voltaje_adc": 1.088, "estado_esp32": "FRESCA", "alerta_enviada": false }
ESP32  ◄────────── respuesta ──────────
{ "fruta": "Naranja", "porcentaje_manchas": 3.32, "estado_diagnosticado": "FRESCA", "comandos": ["tara"] }
```
- **¿Por qué el ESP32 calcula su propio estado si el servidor ya lo hace?** Para que la báscula siga funcionando aunque se caiga la red: el firmware tiene las mismas reglas.
- **Cambio automático de modo:** cuando el ESP32 se conecta, el servidor activa solo el **Modo IoT en Vivo**.

---

## 9. Firmware (`firmware/nutrivision_wokwi.ino`)

### Decisiones de diseño (el "porqué")

| Decisión | Por qué |
|---|---|
| `constexpr` en vez de `#define` | El compilador verifica el tipo y el nombre aparece en los errores. |
| MQ-135 en **GPIO34 (ADC1)** | El **ADC2 lo usa el Wi-Fi**: con Wi-Fi activo, leer pines de ADC2 falla. |
| Divisor **10 kΩ / 18 kΩ** | El MQ-135 se alimenta a 5 V: `5 × 18/28 ≈ 3,21 V`, por debajo del límite de 3,3 V del ESP32. |
| **220 Ω** por canal del LED | Limitan la corriente del LED y del pin (≈ 5–6 mA). |
| **2N2222 + 1 kΩ** para el buzzer | El GPIO solo aporta la corriente de base; la del buzzer la da la fuente. |
| **HX711** | La celda entrega milivoltios; el HX711 amplifica (×128) y convierte con 24 bits. |
| **Media móvil de 5 muestras, sin bloquear** | Atenúa el ruido igual que antes, pero toma UNA muestra cuando el HX711 está listo (`is_ready()`) y la promedia con las 4 anteriores. Antes `get_units(5)` congelaba el loop ~0,5 s. |
| **MQTT con `PubSubClient`** | Telemetría en cuanto cambia (máx. cada 150 ms) y un "latido" cada 1 s. Visión y comandos llegan por suscripción, sin preguntar. |
| **`millis()`** en vez de `delay()` | El loop nunca se detiene: sensores cada 100 ms, OLED cada 250 ms, MQTT en cada vuelta; el HTTP de respaldo solo si MQTT está caído. Antes de cada `POST` se llama `noTone()`. |
| Bandera **`alertaEnviada`** | Antispam: una sola alerta por evento (se publica en `.../alertas` y el bot del servidor la manda a Telegram). Se reinicia al retirar la fruta o con el comando remoto. |
| **Sin token en el firmware** | El bot del servidor envía a Telegram; así el token nunca queda escrito en el código de Wokwi. El envío directo ESP32 → Telegram queda opcional. |
| `struct EstadoSistema` | Todas las variables globales ordenadas en un solo lugar. |
| Clientes HTTP `static` | Reutilizan la conexión TLS; abrir una nueva en cada envío bloquearía ~1 s. |

### `loop()`: ocho funciones, una responsabilidad cada una
1. `leerComandosSerial()`: respaldo manual: `1` Manzana, `2` Banano, `3` Naranja o `{"fruta":"Banano","manchas":40}`.
2. `leerSensores()`: peso (media móvil) y gas cada 100 ms.
3. `mantenerMqtt()`: conecta/reconecta al broker y atiende los mensajes entrantes (`alRecibirMensajeMqtt`: visión y comandos).
4. `sincronizarConServidor()`: respaldo HTTP, solo si MQTT está caído.
5. `calcularNutrientesYEstado()`: calorías, azúcares, estado, un pitido corto al cambiar de estado y alerta.
6. `publicarTelemetriaMqtt()`: publica peso, gas y estado si cambiaron (o cada 1 s).
7. `controlarActuadores()`: LED, buzzer y alerta pendiente (serial + MQTT al bot).
8. `actualizarPantallaOLED()`: fruta, peso, gas, manchas, kcal, azúcar, estado y canal (`MQTT`/`HTTP`/`SinWiFi`).

---

## 9.1 Bot de Telegram (`bot_telegram.py`): `@NutriVisionUTP_bot`

Base: el módulo de reportes del compañero (tabla de conservación, recomendaciones e íconos). Ahora es **interactivo**.

**¿Cómo recibe mensajes?** Con *long polling*: un hilo le pregunta a Telegram `getUpdates` y la petición queda abierta hasta 25 s esperando. No necesita URL pública y funciona igual en local y en Render.

**Menú del chat (botones fijos):**

| Botón / comando | Qué hace |
|---|---|
| 📊 Estado (`/estado`) | Peso, gas con barra ▰▰▱▱, voltaje, estado y conexión del ESP32. Botón 🔄 que actualiza el mismo mensaje. |
| 🍎 Fruta (`/fruta`) | **Foto con la máscara de OpenCV** + fruta, confianza, manchas, estado, etiqueta real, consumo orientativo y recomendación. |
| 🥗 Nutrición | kcal y azúcar de la porción frente a 2000 kcal/día y al máximo OMS de 50 g de azúcar. |
| 🎛 Control | Botones de **tara, buzzer, LED, reiniciar alerta, fruta aleatoria y cambio de modo**: llegan al ESP32 de Wokwi en ~0,2 s. |
| ⏰ Recordatorios / `/recordar 10 revisar el banano` | Lista y cancela recordatorios; crea propios (10 = minutos; también `30s`, `2h`). |
| 📈 Resumen | Exactitud del modelo y pruebas de la sesión. |
| 🔔 Alertas | Elige: todas · solo críticas · silencio. |

**Avisos automáticos** (los decide el "vigilante" de `app.py`, un hilo que revisa el sistema cada 0,5 s):
- Reporte **con foto** cuando una fruta se analiza y su estado se mantiene **2 s** estable (para no avisar mientras se mueve el potenciómetro). Mínimo 6 s entre reportes.
- 🚨 Alerta de SOBREMADURA y 📟 confirmación de la alarma del ESP32.
- 🟢/🔴 cuando el ESP32 de Wokwi se conecta o se desconecta.
- ⏰ **Recordatorio de consumo** según el estado: MADURA → "cómela hoy"; FRESCA → "vuelve a pesarla"; SOBREMADURA → "revísala". En modo demo (`TELEGRAM_RECORDATORIOS_DEMO=1`) llegan en 1–5 minutos; en modo real, en 1–48 horas.

**Seguridad:** solo obedece a los chats de `TELEGRAM_CHAT_ID` (varios separados por coma). A un desconocido le responde con su chat id para que lo autoricen. El token vive en `.env` (en `.gitignore`), nunca en el código.

**Redacción rigurosa:** tiempos "orientativos", habla de indicadores y recomienda revisar olor, textura y aspecto. No certifica inocuidad.

---

## 10. Rigor sobre el sensor MQ-135
- Responde a una **mezcla** de gases (amoníaco, alcoholes, CO₂, compuestos volátiles). **No es selectivo a etileno**.
- `gas_adc` es un **indicador relativo** (código 0–4095), **no ppm**.
- En Wokwi se reemplaza por un **potenciómetro**, y en el Modo Laboratorio el valor es **simulado**.
- Los umbrales 1500 / 2500 son **parámetros experimentales del prototipo**, no límites de inocuidad alimentaria.

---

## 11. Despliegue en Render
1. Subir el proyecto a GitHub (`dataset_crudo/`, `.venv/` y `.env` están en `.gitignore`).
2. En Render: **New → Blueprint** y elegir el repositorio (usa `render.yaml`). También se puede usar **New → Web Service** con Start Command `gunicorn app:app`.
3. En Render → **Environment**, escribir `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` y una clave larga en `TELEGRAM_REPORT_KEY`.
4. Copiar la URL pública (por ejemplo `https://nutrivision-iot.onrender.com`) en `URL_SERVIDOR` del firmware (respaldo HTTP).
5. **Solo una copia del servidor puede escuchar al bot.** Si Render está prendido, en el `.env` local poner `TELEGRAM_ESCUCHAR=0` (o apagar el local).

> El plan gratis "se duerme" tras 15 min sin uso: la primera petición tarda ~50 s. Antes de sustentar, abran la página una vez para despertarlo.

---

## 12. Preguntas probables del docente (respuestas cortas)

**¿Por qué la exactitud es 94 % y no más alta?**
Porque la medimos honestamente (eliminamos la fuga de datos de Kaggle). Los 8 errores que quedan son manzanas y naranjas **podridas**: las dos son redondas y se vuelven cafés.

**¿Cómo arreglaron que la naranja saliera como banano?**
Agregamos el color de la cáscara que sigue sana, la forma (circularidad), la textura y un histograma de bordes que describe la silueta; además, aumento de datos y un comité de 5 redes. Pasamos de 90,4 % a 94,1 % y de 3 a 0 naranjas confundidas con banano.

**¿Qué es MQTT y por qué es más rápido que HTTP?**
Es un protocolo de publicar/suscribir: la conexión queda abierta y el broker reenvía cada mensaje al instante. Con HTTP el ESP32 tenía que preguntar cada 2 s. Pasamos de 2–3 s a ~0,2 s.

**¿Qué pasa si el broker MQTT se cae?**
El ESP32 vuelve solo al HTTP de antes (`/api/esp32/sincronizar`); la OLED muestra `HTTP` en vez de `MQTT`.

**¿Cómo sabe el servidor que Wokwi se detuvo?**
Por la "última voluntad" (LWT): el broker publica `offline` en nombre del ESP32 cuando se corta la conexión.

**¿Cómo evitan que cualquiera controle el ESP32 por Telegram?**
El bot solo obedece a los chat id autorizados en `TELEGRAM_CHAT_ID`.

**¿Qué es la matriz de confusión?**
Una tabla de fruta real contra fruta predicha. La diagonal son los aciertos y fuera de ella los errores. Por ejemplo, 5 naranjas se predijeron como manzana.

**¿Qué diferencia hay entre precisión y recall?**
*Precisión:* de las que la red dijo "Manzana", cuántas lo eran (0,857). *Recall:* de las manzanas reales, cuántas encontró (0,900).

**¿Cómo calculan el porcentaje de manchas?**
Contamos los píxeles de la fruta que son oscuros, marrones o con moho, y los dividimos entre todos los píxeles de la fruta.

**¿Por qué ADC1 y no ADC2?**
Porque el ADC2 lo ocupa el Wi-Fi del ESP32; con Wi-Fi encendido sus lecturas fallan.

**¿Cómo protegen el pin de 3,3 V si el MQ-135 va a 5 V?**
Con un divisor 10 kΩ / 18 kΩ que baja la señal a ≈ 3,21 V.

**¿Qué pasa si se cae internet?**
El ESP32 sigue pesando, leyendo gas y calculando el estado con sus propias reglas. La fruta se puede indicar por el monitor serial. La web tiene el Modo Laboratorio.

**¿Cómo evitan llenar de mensajes el Telegram?**
En el ESP32, la bandera `alertaEnviada` (una alerta por fruta). En el servidor, un reporte por fruta y estado, solo si el estado se mantiene 2 s, con mínimo 6 s entre reportes. Y el usuario puede elegir "solo críticas" o "silencio" en 🔔 Alertas.

**¿Por qué `millis()` y no `delay()`?**
`delay()` congela el microcontrolador. Con `millis()` cada tarea revisa si ya le toca, y nada se bloquea.

**¿El MQ-135 mide el etileno de la fruta?**
No de forma selectiva. Da un indicador relativo de gases volátiles; por eso lo combinamos con la visión y no lo usamos solo.

**¿Qué falta para el prototipo físico?**
Calibrar la celda con masas patrón (50, 100, 200, 500 g), caracterizar el MQ-135 (precalentamiento 24–48 h, R0 en aire limpio, curva Rs/R0) y tomar fotos propias con la webcam del prototipo.

**¿Cuáles son las mejoras futuras?**
- Umbral de manchas por tipo de fruta.
- Comparar con MobileNetV2.
- Base de datos del historial.
- Broker MQTT privado con usuario y contraseña (TLS).
- Guardar recordatorios e historial en una base de datos.
- Más frutas.
