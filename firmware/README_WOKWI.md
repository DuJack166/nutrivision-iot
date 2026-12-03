# Wokwi documentado: circuito y firmware del ESP32

Archivos de esta carpeta:

| Archivo | Para qué sirve |
|---|---|
| `nutrivision_wokwi.ino` | Firmware del ESP32 (se pega en la pestaña `sketch.ino` de Wokwi) |
| `diagram.json` | El circuito: componentes y cables (pestaña `diagram.json`) |
| `libraries.txt` | Librerías que Wokwi instala solo (pestaña `libraries.txt`) |
| `diagrama_flujo_final.mmd` | Diagrama de flujo en Mermaid (se abre en mermaid.live o Draw.io) |

---

## 1. Componentes del circuito `[OBJETIVO 1]`

| Componente en Wokwi | Representa | Función en NutriVision |
|---|---|---|
| `wokwi-esp32-devkit-v1` | ESP32 DevKit V1 | Cerebro: lee sensores, decide el estado, maneja actuadores y se comunica por Wi-Fi |
| `wokwi-hx711` (celda de 5 kg) | Celda de carga + HX711 | **Peso** de la fruta (convertidor de 24 bits con ganancia de 128) |
| `wokwi-potentiometer` | Sensor de gas **MQ-135** | **Gas** que libera la fruta al madurar. Wokwi no tiene MQ-135: el potenciómetro simula su salida analógica |
| `board-ssd1306` (0x3C) | Pantalla OLED 128×64 | Muestra fruta, peso, gas, manchas, calorías, azúcares y estado |
| `wokwi-rgb-led` (cátodo común) | LED de estado | Azul = espera · Verde = fresca · Amarillo = madura · Rojo = podrida |
| 3 × `wokwi-resistor` 220 Ω | Resistencias limitadoras | Protegen el LED y los pines del ESP32 |
| `wokwi-buzzer` | Buzzer pasivo | Un pitido corto cada vez que cambia el estado |

### Acomodo del circuito
Cada componente está del lado del ESP32 donde están sus pines, así los cables no se cruzan sobre la placa ni tapan la pantalla:
- **Derecha** (D18–D23): OLED arriba (cables por encima, la pantalla queda libre), buzzer arriba a la derecha y HX711 con su celda de carga en el centro.
- **Izquierda** (D25–D27, D34): LED RGB con sus 3 resistencias y el potenciómetro (MQ-135) arriba a la izquierda.

## 2. Tabla de conexiones (de `diagram.json`)

| Componente | Pin del componente | Pin del ESP32 | Constante en el `.ino` | Comentario |
|---|---|---|---|---|
| HX711 | VCC / GND | 3V3 / GND | | Alimentación |
| HX711 | DT (datos) | **GPIO19** | `PIN_HX711_DT` | Protocolo serie propio del HX711 |
| HX711 | SCK (reloj) | **GPIO18** | `PIN_HX711_SCK` | |
| OLED SSD1306 | SDA | **GPIO21** | `PIN_OLED_SDA` | Bus I²C estándar del ESP32 |
| OLED SSD1306 | SCL | **GPIO22** | `PIN_OLED_SCL` | Dirección `0x3C` |
| Potenciómetro (MQ-135) | SIG | **GPIO34** | `PIN_MQ135_AO` | **ADC1_CH6**, ver `[CRITERIO 1]` |
| LED RGB | R (con 220 Ω) | **GPIO25** | `PIN_LED_R` | |
| LED RGB | G (con 220 Ω) | **GPIO26** | `PIN_LED_G` | |
| LED RGB | B (con 220 Ω) | **GPIO27** | `PIN_LED_B` | |
| LED RGB | COM | GND | | Cátodo común: HIGH = encendido |
| Buzzer | 2 / 1 | **GPIO23** / GND | `PIN_BUZZER` | Se maneja con `tone()` |

## 3. Criterios de diseño del circuito

- **`[CRITERIO 1]` ¿Por qué GPIO34 (ADC1) para el gas?** El ESP32 tiene dos ADC. El **ADC2 lo usa el radio Wi-Fi**: con Wi-Fi activo, `analogRead()` en un pin del ADC2 falla. El ADC1 funciona siempre. Se usa una resolución de 12 bits (0–4095) y una atenuación de 11 dB (rango ~0–3,3 V).
- **`[CRITERIO 12]` Adaptaciones para el hardware real** (en Wokwi no hacen falta, pero están documentadas en el código):
  - El MQ-135 real se alimenta a 5 V, así que su salida pasa por un **divisor de 10 kΩ / 18 kΩ**: 5 V × 18/28 ≈ **3,21 V**, menos de 3,3 V, y el pin queda protegido.
  - El **LED** lleva **220 Ω** por canal (≈ 5–6 mA).
  - El **buzzer** va con un **transistor 2N2222** y 1 kΩ en la base: el GPIO solo aporta ~3 mA y la corriente del buzzer la da la fuente.
- **¿Por qué HX711 y no el ADC del ESP32 para el peso?** La celda entrega **milivoltios diferenciales**. El HX711 los amplifica (×128) y los convierte con 24 bits. El ADC del ESP32 (12 bits) no tendría resolución suficiente.

## 4. Cómo trabaja el firmware (orden del `loop()`)

```
loop()  ← se repite miles de veces por segundo, SIN delay()   [CRITERIO 3]
 ├─ leerComandosSerial()        respaldo: 1/2/3 o JSON por el monitor serial
 ├─ leerSensores()              cada 100 ms: peso (media móvil de 5) y gas
 ├─ mantenerMqtt()              recibe al instante la fruta y los comandos
 ├─ sincronizarConServidor()    respaldo HTTP cada 2 s (solo si MQTT está caído)
 ├─ calcularNutrientesYEstado() calorías, azúcares y FRESCA/MADURA/PODRIDA
 ├─ publicarTelemetriaMqtt()    envía peso, gas y estado al servidor y a la web
 ├─ controlarActuadores()       LED, buzzer y alerta pendiente
 └─ actualizarPantallaOLED()    cada 250 ms
```

Cada función empieza con `tocaEjecutar(ultimaVez, intervalo)`: si todavía no pasó su intervalo, **regresa de inmediato**. Así ninguna tarea detiene a las demás. La única espera bloqueante del programa es la conexión Wi-Fi inicial dentro de `setup()`.

## 5. Reglas del estado (`clasificarEstado()`, iguales a `reglas_estado.py`)

| Orden | Condición | Estado | LED | Buzzer |
|---|---|---|---|---|
| 0 | Peso ≤ 10 g | ESPERA | Azul | — |
| 1 | Moho ≥ 8 % | PODRIDA | Rojo | 2000 Hz, 250 ms |
| 2 | Manzana o naranja con manchas ≥ 15 % | PODRIDA | Rojo | 2000 Hz, 250 ms |
| 3 | Gas < 1500 ADC y manchas < 15 % | FRESCA | Verde | 1200 Hz, 120 ms |
| 4 | Gas < 2500 ADC y manchas < 35 % (banano: < 52 %) | MADURA | Amarillo | 1500 Hz, 150 ms |
| 5 | Cualquier otro caso | PODRIDA → **alerta** | Rojo | 2000 Hz, 250 ms |

**Cálculo nutricional:** `calorías = (peso / 100) × kcal por 100 g` (Manzana 52, Banano 89, Naranja 47 kcal; azúcares 10,4 / 12,2 / 9,4 g).
**Voltaje del gas:** `V = ADC × 3,3 / 4095`.

## 6. Comunicación

| Canal | Dirección | Contenido |
|---|---|---|
| MQTT `.../telemetria` | ESP32 → servidor y web | peso, gas, voltaje, estado (cuando cambia; mínimo 1 vez/s) |
| MQTT `.../vision` | servidor **y página web** → ESP32 | fruta, % de manchas, % de moho y versión (mensaje retenido) |
| MQTT `.../comandos` | web/Telegram → ESP32 | `tara`, `quitar_tara`, `buzzer`, `probar_led`, `reiniciar_alerta` |
| MQTT `.../alertas` | ESP32 → bot | evento PODRIDA (el bot lo reenvía a Telegram) |
| MQTT `.../presencia` | ESP32 → todos | `online` / `offline` (mensaje de "última voluntad", LWT) |
| HTTP `POST /api/esp32/sincronizar` | ESP32 ⇄ servidor | respaldo si MQTT no responde |
| Monitor serial | usuario → ESP32 | respaldo sin servidor |

Broker: `broker.hivemq.com:1883` · Prefijo de los temas: `utp/nutrivision-iot/gomez-guapacha`.

## 7. Cómo correrlo en Wokwi (paso a paso)

1. Entrar a wokwi.com → **New Project → ESP32**.
2. Pegar `nutrivision_wokwi.ino` en `sketch.ino`, `diagram.json` en `diagram.json` y crear `libraries.txt` con el contenido de este repositorio.
3. Pulsar ▶. En el monitor serial aparece `Conectando a Wi-Fi... conectado.` y luego `[MQTT] Conectado`.
4. **Peso:** clic en el HX711 y mover el deslizador. **Gas:** girar el potenciómetro.
5. **Fruta:** abrir la web (Render) y pulsar *Colocar Fruta Aleatoria*, o escribir en el monitor serial:
   - `1` = Manzana, `2` = Banano, `3` = Naranja
   - `{"fruta":"Banano","manchas":40.0,"moho":0}`

### Pruebas de escritorio rápidas para la demostración

| Acción en Wokwi | Resultado esperado |
|---|---|
| Peso en 0, gas bajo | OLED "Coloque una fruta", LED **azul** |
| Serial `1`, peso ~170 g, gas < 1500 | **FRESCA**, LED verde, ~88 kcal |
| Subir el gas a ~2000 | **MADURA**, LED amarillo |
| Subir el gas a > 2500 | **PODRIDA – NO APTA**, LED rojo, un pitido y alerta a Telegram (solo una vez) |
| Serial `{"fruta":"Naranja","manchas":0,"moho":12}` | **PODRIDA** por moho aunque el gas sea bajo |
| Botón «Tara remota» con 170 g | Peso 0, la OLED muestra «TARA» y la web «TARA APLICADA» |
| Bajar el deslizador del HX711 con la tara activa | Peso negativo (como una báscula real) |
| Botón «Quitar tara» | Vuelve al cero original y al peso real, sin reiniciar nada |

## 8. Tara y «Quitar tara»

- **Tara** (`tara`): el peso que hay en ese momento pasa a ser el nuevo cero, igual que en una báscula de cocina. La OLED muestra **TARA** arriba.
- Si después se retira peso, la lectura queda **negativa**. Antes se recortaba a 0 y parecía que la báscula se había «pegado».
- **Quitar tara** (`quitar_tara`): vuelve al cero original de la tara inicial de `setup()` (`balanza.set_offset(offsetInicialBalanza)`). Funciona desde la web, desde Telegram y en el Modo Laboratorio. Nunca hace falta reiniciar el servidor.

## 9. ¿Qué es MQTT y cómo se conecta Wokwi? (explicación para la sustentación)

**MQTT** es un protocolo de mensajería para IoT basado en **publicar / suscribirse**. Funciona como un grupo de chat con «temas»:

```
                     ┌──────────────────────────────┐
   ESP32 (Wokwi) ──► │   BROKER  broker.hivemq.com  │ ──► Página web (navegador)
   publica peso/gas  │  (el "cartero": recibe y     │ ──► Servidor Flask (Render)
                     │   reparte por TEMA)          │
   ESP32 ◄────────── │                              │ ◄── Página / servidor publican
   recibe fruta y    └──────────────────────────────┘     la fruta y los comandos
   comandos
```

1. Nadie se conecta directo con nadie: **todos se conectan al broker**, un servidor público intermediario.
2. Quien envía **publica** un mensaje en un tema (por ejemplo `utp/nutrivision-iot/gomez-guapacha/telemetria`).
3. El broker lo **reenvía al instante** a todos los que están **suscritos** a ese tema. La conexión queda abierta, así que no hay que preguntar a cada rato como con HTTP: los mensajes llegan en unos 0,2 s.
4. **Mensaje retenido:** el broker guarda el último mensaje de `/vision` y `/presencia`. Si el ESP32 se conecta después, recibe enseguida la fruta actual.
5. **Última voluntad (LWT):** al conectarse, el ESP32 le deja al broker el mensaje `offline`. Si la simulación se cierra, el broker lo publica por él, y la página y el servidor se enteran solos (el panel vuelve al Modo Laboratorio).

**¿Cómo se conecta cada parte?**

| Quién | Cómo llega al broker | Por qué |
|---|---|---|
| ESP32 en Wokwi | MQTT normal, puerto **1883** (librería `PubSubClient`) | Es lo que permite la red `Wokwi-GUEST` |
| Página web | **WebSocket seguro** `wss://…:8884/mqtt` (librería `mqtt.js`) | Un navegador no puede abrir TCP directo; la página es https |
| Servidor Flask | **WebSocket seguro** puerto **8884** (`paho-mqtt`) | Pasa mejor los firewalls de la nube (en Render el 1883 se caía) |

**¿Qué significan las dos etiquetas de la página?**
- **«MQTT ⚡»**: la *página* está conectada al broker.
- **«Wokwi CONECTADO»**: el *ESP32* está vivo. Se cumple si la página recibe su telemetría en los últimos 2 s **o** si el servidor lo ve.

**¿Y antes de MQTT?** En la primera versión el ESP32 enviaba cada 2 s un `POST /api/esp32/sincronizar` (HTTP) a Render y en la respuesta recibía la fruta y los comandos. Funcionaba, pero cada petición abría una conexión segura que tardaba ~1 s y un comando podía tardar 2–3 s. Ese camino **sigue existiendo como respaldo**: si el ESP32 no logra conectarse al broker, vuelve solo a HTTP.

