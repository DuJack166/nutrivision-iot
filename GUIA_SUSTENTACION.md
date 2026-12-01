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
| `motor_vision.py` | Visión artificial | Separa la fruta del fondo, mide manchas y extrae 44 números para la red. |
| `preparar_dataset.py` | Preparación de datos | Elige 135 fotos balanceadas (15 por fruta y estado) según su % real de manchas. |
| `reglas_estado.py` | Reglas de diagnóstico | Umbrales de gas y manchas (FRESCA / MADURA / SOBREMADURA) que usan el servidor y el entrenamiento; el firmware los copia. |
| `entrenar_modelo.py` | Entrenamiento | Entrena la red neuronal y mide su exactitud con fotos que nunca vio. |
| `modelo_frutas.joblib` | Modelo entrenado | La red neuronal guardada, lista para usar. |
| `metricas_modelo.json` | Resultados | Exactitud, precisión por fruta, matriz de confusión y errores. |
| `datos_dataset.json` | Metadatos | Fruta, estado real, peso patrón y gas esperado de cada una de las 135 fotos. |
| `app.py` | Servidor Flask | El "cerebro central": une visión, red neuronal, ESP32 y página web. |
| `templates/index.html` | Página web | Estructura de la interfaz (pestañas, paneles, botones). |
| `static/css/estilos.css` | Estilos | Colores, tamaños y diseño adaptable. |
| `static/js/app.js` | Lógica web | Consulta el servidor cada segundo, pinta datos y hace sonar el buzzer del navegador. |
| `static/js/gemelo3d.js` | Gemelo digital | Réplica 3D del prototipo con Three.js: la fruta se ve según su estado y el gas viaja de la fruta al MQ-135. |
| `static/js/graficas.js` | Gráficas | Historial de peso y gas con Chart.js. |
| `firmware/nutrivision_wokwi.ino` | Firmware ESP32 | Lee sensores, sincroniza con el servidor y controla OLED, LED, buzzer y Telegram. |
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

## 4. La red neuronal (`entrenar_modelo.py`)

- **Modelo:** `MLPClassifier` de scikit-learn, un **perceptrón multicapa**.
- **Arquitectura:** 44 entradas → 64 neuronas → 32 neuronas → 3 salidas (Manzana, Banano, Naranja). Activación **ReLU**.
- **Antes de la red:** `StandardScaler` pone todas las características en la misma escala (media 0, desviación 1). Sin eso, las variables con números grandes dominarían el aprendizaje.
- **`early_stopping`:** detiene el entrenamiento cuando deja de mejorar en una validación interna, para evitar **sobreajuste** (memorizar en vez de aprender). Paró en 45 épocas.
- **Datos:** 2400 fotos de `train` (**hasta 400 por carpeta**, antes 250). Prueba con **135 fotos** que nunca vio.

### ¿Por qué un MLP y no una CNN como MobileNetV2?
Entrena en segundos en un portátil, no necesita GPU, el archivo pesa unos 70 KB y cada característica de entrada se puede explicar (color y forma). MobileNetV2 queda como mejora futura para comparar.

### Funciones

| Función | Qué hace |
|---|---|
| `obtener_nombre_base` | Quita el prefijo de aumento: `rotated_by_15_Screen Shot X.png` → `Screen Shot X.png`. |
| `obtener_fotos_base_de_prueba` | Lista las 135 fotos de prueba por su nombre base. |
| `obtener_firmas_de_prueba` | Calcula la huella visual de las 135 fotos de prueba. |
| `agrupar_por_foto_base` / `elegir_representante` / `es_gemela_de_prueba` | Agrupan cada foto con sus copias aumentadas y detectan si es la **misma fruta** que una foto de prueba aunque tenga otro nombre. |
| `cargar_datos_entrenamiento` | Toma hasta 400 fotos por carpeta de `train` **excluyendo variantes y gemelas visuales de las fotos de prueba**. |
| `cargar_datos_prueba` | Carga las 135 fotos con su etiqueta real, su % de manchas y su gas esperado. |
| `evaluar_estados` | Mide el acierto de **estado** con las reglas de `reglas_estado.py` usando la fruta que **predijo** la red. |
| `crear_modelo` | Arma el `Pipeline` StandardScaler + MLPClassifier. |
| `main` | Entrena, evalúa, guarda `modelo_frutas.joblib` y `metricas_modelo.json`. |

### Resultados reales (135 fotos no vistas)

**Tipo de fruta (red neuronal):**

| Fruta | Precisión | Recall | F1 |
|---|---|---|---|
| Manzana | 0,872 | 0,911 | 0,891 |
| Banano | 0,882 | 1,000 | 0,938 |
| Naranja | 0,973 | 0,800 | 0,878 |
| **Exactitud global** | | | **90,37 %** (122 de 135) |

- **Por estado de la fruta:** FRESCA 97,8 % · MADURA 95,6 % · SOBREMADURA 77,8 %.
- **Error más común:** naranja podrida confundida con manzana o banano (9 de los 13 errores). Al pudrirse, la cáscara se vuelve marrón y opaca y los colores de las frutas se parecen.

**Estado (reglas de umbral sobre el % de manchas):**
- Solo cámara: **99,26 %** (134 de 135). Con gas simulado: **100 %**.
- **Ojo, dilo así en la sustentación:** las fotos se eligieron con rangos de manchas que dejan margen frente a esos mismos umbrales, así que esta cifra mide la **coherencia** del sistema, no una validación independiente. El único error es una naranja que la red confundió con banano: le aplicó el umbral del banano (52 %) a 51 % de manchas.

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
| `POST /api/esp32/sincronizar` | **Canal con el ESP32** (ver sección 8). |
| `GET /api/estado` | La web lo consulta cada segundo: lecturas, conexión, historial y último análisis. |
| `POST /api/modo` | Cambia entre `WOKWI` y `LABORATORIO`. |
| `GET /api/dataset` | Las 135 muestras para la galería. |
| `POST /api/dataset/seleccionar` | Coloca una muestra (por `id` o aleatoria) y la analiza de verdad. |
| `POST /api/vision/subir` | Analiza una foto subida o capturada con la cámara web. |
| `POST /api/comando` | Envía `tara`, `buzzer`, `probar_led` o `reiniciar_alerta` al ESP32. |
| `GET /api/analisis-error` | Error de peso (g y %), voltaje, nutrición y matriz de estados de las pruebas hechas. |
| `GET /api/metricas` | Métricas del entrenamiento para la pestaña de Sustentación. |

---

## 8. Comunicación Wokwi ↔ Flask (HTTP REST)

Cada **2 s** (o a los **0,8 s** si el peso cambia más de 5 g o el gas más de 80 ADC) el ESP32 hace un `POST` con su telemetría y el servidor responde con lo que la visión artificial sabe y con los comandos pendientes:

```
ESP32  ──POST /api/esp32/sincronizar──►  Servidor Flask
{ "peso_gramos": 127.8, "gas_adc": 3150, "voltaje_adc": 2.54,
  "estado_esp32": "SOBREMADURA", "alerta_enviada": true }

ESP32  ◄────────── respuesta ──────────  Servidor Flask
{ "fruta": "Banano", "porcentaje_manchas": 73.99,
  "estado_diagnosticado": "SOBREMADURA", "comandos": ["buzzer"] }
```

- **¿Por qué HTTP REST y no MQTT?** Es más simple de implementar y de depurar (se prueba con `curl`) y funciona con Render gratis. MQTT queda como mejora para menor latencia.
- **¿Por qué el ESP32 "pregunta" (polling) en vez de que el servidor le escriba?** El ESP32 en Wokwi está detrás de una red que no acepta conexiones entrantes. Que el ESP32 inicie la conexión funciona siempre.
- **Comandos de un solo uso:** al entregarlos, la cola se vacía, así el buzzer no suena dos veces.
- **¿Por qué el ESP32 calcula su propio estado si el servidor ya lo hace?** Para que la báscula siga funcionando aunque se caiga la red: el firmware tiene las mismas reglas.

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
| **Promedio de 5 muestras** | Atenúa ruido y vibraciones de la báscula. |
| **`millis()`** en vez de `delay()` | El loop nunca se detiene: sensores cada 500 ms, sincronización cada 2000 ms con disparo rápido (timeout HTTP de 8 s), buzzer y LED sin bloquear. Antes de cada `POST` se llama `noTone()` para que el buzzer nunca quede sonando. |
| Bandera **`alertaEnviada`** | Antispam: una sola alerta a Telegram por evento. Se reinicia al retirar la fruta o con el comando remoto. |
| `struct EstadoSistema` | Todas las variables globales ordenadas en un solo lugar. |
| Clientes HTTP `static` | Reutilizan la conexión TLS; abrir una nueva en cada envío bloquearía ~1 s. |

### `loop()`: seis funciones, una responsabilidad cada una
1. `leerComandosSerial()`: respaldo manual: `1` Manzana, `2` Banano, `3` Naranja o `{"fruta":"Banano","manchas":40}`.
2. `leerSensores()`: peso y gas cada 500 ms.
3. `sincronizarConServidor()`: POST cada 2 s (o antes si cambian los sensores), aplica la visión y los comandos e imprime `[HTTP] OK -> Peso | Gas | Fruta`.
4. `calcularNutrientesYEstado()`: calorías, azúcares, estado, un único pitido corto al cambiar de estado y alerta.
5. `controlarActuadores()`: LED, buzzer y envío de la alerta pendiente (Telegram + serial).
6. `actualizarPantallaOLED()`: fruta, peso, gas, manchas, kcal, azúcar y estado.

### Mensaje de Telegram (redacción rigurosa)
Habla de **"indicadores"** y **"umbrales experimentales"**. **No** afirma que detecta etileno y **no** promete cuánto tiempo le queda a la fruta. Recomienda revisar olor, textura y aspecto.

---

## 10. Rigor sobre el sensor MQ-135
- Responde a una **mezcla** de gases (amoníaco, alcoholes, CO₂, compuestos volátiles). **No es selectivo a etileno**.
- `gas_adc` es un **indicador relativo** (código 0–4095), **no ppm**.
- En Wokwi se reemplaza por un **potenciómetro**, y en el Modo Laboratorio el valor es **simulado**.
- Los umbrales 1500 / 2500 son **parámetros experimentales del prototipo**, no límites de inocuidad alimentaria.

---

## 11. Despliegue en Render
1. Subir el proyecto a GitHub (`dataset_crudo/` y `.venv/` están en `.gitignore`).
2. En Render: **New → Blueprint** y elegir el repositorio (usa `render.yaml`). También se puede usar **New → Web Service** con Start Command `gunicorn app:app`.
3. Copiar la URL pública (por ejemplo `https://nutrivision-iot.onrender.com`) en `URL_SERVIDOR` del firmware.

> El plan gratis "se duerme" tras 15 min sin uso: la primera petición tarda ~50 s. Antes de sustentar, abran la página una vez para despertarlo.

---

## 12. Preguntas probables del docente (respuestas cortas)

**¿Por qué la exactitud es 91,7 % y no más alta?**
Porque la medimos honestamente: eliminamos la fuga de datos de Kaggle. Con la fuga daba 98,3 %. Los errores se concentran en frutas podridas, cuyo color se vuelve marrón y parecido entre especies.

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
Con la bandera `alertaEnviada`: una sola alerta por fruta; se reinicia al retirarla o con el botón "Reiniciar alerta".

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
- MQTT o WebSockets en vez de polling.
- Más frutas.
