/*
 * ============================================================================
 *  Proyecto      : NutriVision IoT - Báscula inteligente para frutas
 *  Archivo       : nutrivision_wokwi.ino (firmware ESP32 DevKit V1)
 *  Autores       : Juan Camilo Gómez Legarda
 *                  Julián Andrés Guapacha Rozo
 *  Institución   : Universidad Tecnológica de Pereira
 *                  Laboratorio de Electrónica Digital
 *  Docente       : Leonardo Tafur Correales
 *  Entorno       : Wokwi (simulación) - Arduino-ESP32
 *  Versión       : 3.1 (MQTT + respaldo HTTP, estados FRESCA/MADURA/PODRIDA)
 *  Fecha         : diciembre de 2026
 * ----------------------------------------------------------------------------
 *  ¿Qué hace?
 *    1. Pesa la fruta (celda de carga + HX711) y lee el gas (MQ-135, en Wokwi
 *       un potenciómetro en GPIO34) cada 100 ms, SIN bloquear el loop.
 *    2. TIEMPO REAL por MQTT (broker público HiveMQ): publica la telemetría
 *       apenas cambia (máx. ~7 veces/s, mínimo 1 vez/s) y recibe AL INSTANTE
 *       la fruta reconocida por la red neuronal y los comandos remotos que
 *       se pulsan en la web o en el bot de Telegram (~0,2 s).
 *    3. Respaldo HTTP: si el broker MQTT no responde, sincroniza cada 2 s con
 *       POST /api/esp32/sincronizar (el método de la versión anterior).
 *    4. Calcula calorías, azúcares y el estado (FRESCA / MADURA / PODRIDA)
 *       con las MISMAS reglas que usa el servidor.
 *    5. Muestra todo en la OLED, colorea el LED RGB, suena el buzzer y, en
 *       PODRIDA, publica la alerta (una sola vez por evento): el bot de
 *       Telegram del servidor la reenvía al celular con foto y datos.
 *    6. Respaldo sin servidor: por el monitor serial se puede escribir
 *       1 (Manzana), 2 (Banano), 3 (Naranja) o un JSON
 *       {"fruta":"Banano","manchas":40.0}
 * ============================================================================
 */

// ============================================================================
//  MAPA PARA LA SUSTENTACIÓN (en VS Code: Ctrl+F o Cmd+F y buscar la etiqueta)
// ----------------------------------------------------------------------------
//  [OBJETIVO 1] Circuito: HX711, MQ-135 (potenciómetro), OLED, LED RGB, buzzer
//  [OBJETIVO 3] Firmware no bloqueante, MQTT + HTTP, nutrición, estado, OLED
//  [OBJETIVO 4] Alerta de fruta PODRIDA hacia el bot de Telegram
//  [CRITERIO 1]  ADC1 para el gas         [CRITERIO 7]  MQTT + respaldo HTTP/serial
//  [CRITERIO 2]  Visión en el servidor    [CRITERIO 8]  Mismos umbrales que Python
//  [CRITERIO 3]  millis(), sin delay()    [CRITERIO 10] Una alerta por evento
//  [CRITERIO 4]  Sin token en el código   [CRITERIO 12] Divisor, 220 Ω y 2N2222
//  [CRITERIO 6]  Fusión de sensores
//  Circuito documentado: firmware/README_WOKWI.md | Flujo: diagrama_flujo_final.mmd
// ============================================================================

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <HX711.h>
#include <ArduinoJson.h>
#include <PubSubClient.h>          // Cliente MQTT (tiempo real)
#include <UniversalTelegramBot.h>  // Opcional: alerta directa ESP32 -> Telegram

// ============================================================================
//  1. CONFIGURACIÓN DEL USUARIO
//     La URL ya apunta al servidor desplegado en Render (respaldo HTTP).
//     Las alertas a Telegram las envía el BOT del servidor (bot_telegram.py):
//     así el token nunca queda escrito en el firmware. Solo si se quiere que
//     el ESP32 escriba DIRECTO a Telegram, se reemplazan el token y el chat ID
//     en la copia de Wokwi (nunca en el repositorio público).
// ============================================================================
// [CRITERIO 7] URL del respaldo HTTP en Render (si MQTT no responde).
constexpr const char* URL_SERVIDOR = "https://nutrivision-iot.onrender.com/api/esp32/sincronizar";
// [CRITERIO 4] Sin token real en el código: el bot del servidor lo lee de variables de entorno.
constexpr const char* TOKEN_BOT_TELEGRAM = "TU_TOKEN_DE_BOTFATHER";
constexpr const char* ID_CHAT_TELEGRAM = "TU_CHAT_ID";

// MQTT: broker público (no necesita cuenta). Puerto 1883 = MQTT sin cifrar,
// el que permite la red Wokwi-GUEST. El PREFIJO debe ser IGUAL al de
// canal_mqtt.py (variable MQTT_PREFIJO): funciona como "nombre del canal".
// [OBJETIVO 3] [CRITERIO 7] Canal MQTT bidireccional (cada tema funciona como un "canal").
constexpr const char* BROKER_MQTT = "broker.hivemq.com";
constexpr uint16_t PUERTO_MQTT = 1883;
#define PREFIJO_MQTT "utp/nutrivision-iot/gomez-guapacha"
constexpr const char* TEMA_TELEMETRIA = PREFIJO_MQTT "/telemetria";  // ESP32 -> servidor y web
constexpr const char* TEMA_VISION = PREFIJO_MQTT "/vision";          // servidor -> ESP32
constexpr const char* TEMA_COMANDOS = PREFIJO_MQTT "/comandos";      // web/Telegram -> ESP32
constexpr const char* TEMA_ALERTAS = PREFIJO_MQTT "/alertas";        // ESP32 -> bot de Telegram
constexpr const char* TEMA_PRESENCIA = PREFIJO_MQTT "/presencia";    // "online" / "offline"

// Red Wi-Fi abierta que ofrece el simulador Wokwi (con salida a internet).
constexpr const char* NOMBRE_RED_WIFI = "Wokwi-GUEST";
constexpr const char* CLAVE_RED_WIFI = "";
// El punto de acceso de Wokwi transmite en el canal 6: indicarlo evita que el
// ESP32 escanee los 13 canales y la conexión es casi instantánea.
constexpr int32_t CANAL_WIFI_WOKWI = 6;

// ============================================================================
//  2. PINES (constexpr tipado en lugar de #define: el compilador verifica el
//     tipo y el valor aparece con nombre en los mensajes de error)
// ============================================================================

// [OBJETIVO 1] Pines del circuito de Wokwi (detalle en firmware/README_WOKWI.md).
// HX711 - Convertidor de 24 bits para la celda de carga.
// ¿Por qué HX711 y no el ADC del ESP32? La celda entrega milivoltios
// diferenciales; el HX711 trae amplificador (ganancia 128) y 24 bits.
constexpr uint8_t PIN_HX711_SCK = 18;
constexpr uint8_t PIN_HX711_DT = 19;

// OLED SSD1306 por I2C (bus estándar del ESP32).
constexpr uint8_t PIN_OLED_SDA = 21;
constexpr uint8_t PIN_OLED_SCL = 22;
constexpr uint8_t DIRECCION_OLED = 0x3C;
constexpr int16_t ANCHO_OLED = 128;
constexpr int16_t ALTO_OLED = 64;

// [CRITERIO 1] Gas en ADC1 (el ADC2 falla con Wi-Fi activo).  [CRITERIO 12] Divisor 10 kΩ / 18 kΩ.
// MQ-135 (en Wokwi: potenciómetro). GPIO34 = ADC1_CH6.
// ¿Por qué ADC1? El ADC2 del ESP32 lo usa el radio Wi-Fi: con Wi-Fi activo,
// analogRead() en pines de ADC2 falla. ADC1 funciona siempre.
// En el prototipo físico el MQ-135 se alimenta a 5 V y su salida pasa por un
// divisor 10 kΩ / 18 kΩ: 5 V × 18/(10+18) ≈ 3,21 V < 3,3 V, protegiendo el pin.
constexpr uint8_t PIN_MQ135_AO = 34;

// [CRITERIO 12] Resistencias de 220 Ω para proteger el LED y el GPIO.
// LED RGB de cátodo común: cada canal lleva una resistencia de 220 Ω en serie
// para limitar la corriente del LED y del GPIO (≈ 5-6 mA por canal).
constexpr uint8_t PIN_LED_R = 25;
constexpr uint8_t PIN_LED_G = 26;
constexpr uint8_t PIN_LED_B = 27;

// [CRITERIO 12] En hardware real el buzzer va con transistor 2N2222.
// Buzzer pasivo (necesita una señal con frecuencia: tone()).
// En hardware real se maneja con un transistor 2N2222 y 1 kΩ en la base:
// el GPIO solo aporta ~3 mA de base y la corriente del buzzer la da la fuente.
constexpr uint8_t PIN_BUZZER = 23;

// ============================================================================
//  3. PARÁMETROS DE MEDICIÓN Y UMBRALES (idénticos a reglas_estado.py)
// ============================================================================
constexpr float FACTOR_ESCALA_WOKWI = 0.42f;      // Propio de Wokwi; calibrar con masas patrón en hardware real.
// Media móvil de 5 lecturas: atenúa el ruido igual que get_units(5), pero
// sin bloquear: se toma UNA muestra cuando el HX711 está listo y se promedia
// con las 4 anteriores. (get_units(5) congelaba el loop ~0,5 s.)
constexpr uint8_t MUESTRAS_PROMEDIO_HX711 = 5;
constexpr uint8_t MUESTRAS_TARA_INICIAL = 10;

constexpr uint8_t RESOLUCION_ADC_BITS = 12;       // Códigos de 0 a 4095.
constexpr uint16_t VALOR_MAXIMO_ADC = 4095;
constexpr float VOLTAJE_REFERENCIA_ADC = 3.3f;

// [CRITERIO 8] Umbrales IGUALES a reglas_estado.py (misma lógica en ESP32 y servidor).
constexpr float UMBRAL_PESO_MINIMO_G = 10.0f;     // Menos de 10 g = báscula vacía.
constexpr uint16_t UMBRAL_GAS_FRESCA = 1500;
constexpr uint16_t UMBRAL_GAS_MADURA = 2500;
constexpr float UMBRAL_MANCHAS_FRESCA = 15.0f;
constexpr float UMBRAL_MANCHAS_MADURA = 35.0f;
// El banano se llena de pecas al madurar: tolera más manchas antes de PODRIDA.
constexpr float UMBRAL_MANCHAS_MADURA_BANANO = 52.0f;
// Moho visible (gris, blanco o verde-azulado): con 8 % o más, la fruta está
// PODRIDA aunque el resto de la cáscara se vea bien.
constexpr float UMBRAL_MOHO_PODRIDA = 8.0f;

// [CRITERIO 3] Intervalos independientes: el loop nunca usa delay().
// Tiempos no bloqueantes con millis(): el loop nunca se detiene esperando.
constexpr unsigned long INTERVALO_SENSORES_MS = 100;
constexpr unsigned long INTERVALO_PANTALLA_MS = 250;
// Telemetría MQTT: se publica en cuanto el peso cambia > 1 g o el gas > 15
// ADC (como máximo cada 150 ms) y, aunque nada cambie, 1 vez por segundo
// como "latido" para que el servidor sepa que el ESP32 sigue vivo.
constexpr unsigned long INTERVALO_MINIMO_MQTT_MS = 150;
constexpr unsigned long INTERVALO_LATIDO_MQTT_MS = 1000;
constexpr float CAMBIO_PESO_MQTT_G = 1.0f;
constexpr int CAMBIO_GAS_MQTT_ADC = 15;
constexpr unsigned long INTERVALO_REINTENTO_MQTT_MS = 3000;
constexpr uint16_t SEGUNDOS_KEEPALIVE_MQTT = 10;  // sin latido en ~15 s el broker publica "offline"
constexpr uint16_t TAMANO_BUFFER_MQTT = 512;
// Respaldo HTTP con Render (solo si MQTT no está conectado):
//   - Normal: cada 2 s.
//   - Rápida: si el peso cambia más de 5 g o el gas más de 80 ADC respecto al
//     último envío, se envía antes, pero nunca con menos de 0,8 s entre envíos
//     (así mover los sensores en Wokwi se ve casi al instante en la página).
constexpr unsigned long INTERVALO_SINCRONIZACION_MS = 2000;
constexpr unsigned long INTERVALO_MINIMO_SINCRONIZACION_MS = 800;
constexpr float CAMBIO_PESO_PARA_ENVIO_G = 5.0f;
constexpr int CAMBIO_GAS_PARA_ENVIO_ADC = 80;
constexpr unsigned long INTERVALO_REINTENTO_WIFI_MS = 10000;
constexpr unsigned long TIEMPO_MAXIMO_CONEXION_WIFI_MS = 10000;
// 8 s de espera: el saludo TLS de Wokwi con Render es lento y, con menos
// tiempo, la conexión se cortaba (errores HTTP -1 y -5).
constexpr uint16_t TIEMPO_ESPERA_HTTP_MS = 8000;  // http.setTimeout(8000)
constexpr unsigned long DURACION_PRUEBA_LED_MS = 2000;
constexpr unsigned long DURACION_PASO_PRUEBA_LED_MS = 500;  // rojo, verde, azul y blanco
constexpr uint16_t PAUSA_PUNTO_CONEXION_WIFI_MS = 250;      // solo en setup()
// Si el broker no responde, connect() no puede trabar el loop más de 3 s.
constexpr uint16_t SEGUNDOS_TIMEOUT_SOCKET_MQTT = 3;

// Buzzer: UN solo pulso corto por evento (nunca más de 0,25 s ni en bucle).
// Cada estado se distingue por su frecuencia y su duración. Mismos valores
// que usa la interfaz web.
constexpr uint16_t FRECUENCIA_FRESCA_HZ = 1200;
constexpr uint16_t FRECUENCIA_MADURA_HZ = 1500;
constexpr uint16_t FRECUENCIA_PODRIDA_HZ = 2000;
constexpr uint16_t FRECUENCIA_PRUEBA_HZ = 2000;
constexpr unsigned long DURACION_PITIDO_FRESCA_MS = 120;
constexpr unsigned long DURACION_PITIDO_MADURA_MS = 150;
constexpr unsigned long DURACION_PITIDO_PODRIDA_MS = 250;
constexpr unsigned long DURACION_PITIDO_PRUEBA_MS = 200;

// ============================================================================
//  4. TABLA NUTRICIONAL (por cada 100 g, referencia USDA FoodData Central)
// ============================================================================
struct InformacionNutricional {
  const char* nombreFruta;
  float caloriasPor100g;
  float azucaresPor100g;
};

// [OBJETIVO 3] Tabla nutricional (USDA) para calcular calorías y azúcares.
constexpr InformacionNutricional TABLA_NUTRICIONAL[] = {
  {"Manzana", 52.0f, 10.4f},
  {"Banano", 89.0f, 12.2f},
  {"Naranja", 47.0f, 9.4f},
};
constexpr uint8_t CANTIDAD_FRUTAS = sizeof(TABLA_NUTRICIONAL) / sizeof(TABLA_NUTRICIONAL[0]);

// ============================================================================
//  5. ESTADO GLOBAL ORGANIZADO
// ============================================================================
enum class EstadoFruta { Espera, Fresca, Madura, Podrida };

struct PitidoBuzzer {
  bool estaSonando = false;
  unsigned long finPitidoMs = 0;
};

// Clean Code: todo el estado del programa agrupado en UNA sola estructura.
struct EstadoSistema {
  // Mediciones
  float pesoGramos = 0.0f;
  uint16_t gasAdc = 0;
  float voltajeAdc = 0.0f;

  // Visión artificial (llega del servidor o del monitor serial)
  String frutaDetectada = "Ninguna";
  float porcentajeManchas = 0.0f;
  float porcentajeMoho = 0.0f;
  String ultimaFrutaServidor = "Ninguna";
  float ultimasManchasServidor = -1.0f;

  // Resultados
  float caloriasEstimadas = 0.0f;
  float azucaresEstimados = 0.0f;
  EstadoFruta estadoActual = EstadoFruta::Espera;
  EstadoFruta estadoAnterior = EstadoFruta::Espera;

  // Alertas y actuadores
  bool alertaEnviada = false;            // Antispam: una alerta por evento.
  bool alertaPendiente = false;
  unsigned long finPruebaLedMs = 0;
  unsigned long inicioPruebaLedMs = 0;
  PitidoBuzzer buzzer;

  // Media móvil del peso (lectura no bloqueante del HX711)
  float muestrasPeso[MUESTRAS_PROMEDIO_HX711] = {0};
  long offsetInicialBalanza = 0;          // Cero original (tara con el plato vacío en setup)
  bool taraActiva = false;                // true tras una tara remota, hasta "quitar_tara"
  uint8_t indiceMuestraPeso = 0;
  uint8_t muestrasPesoValidas = 0;

  // Comunicación
  bool servidorConfigurado = false;
  long ultimaVersionVision = -1;          // versión del análisis recibido por MQTT
  float ultimoPesoPublicadoMqtt = -1.0f;
  int ultimoGasPublicadoMqtt = -1;
  unsigned long ultimaPublicacionMqttMs = 0;
  unsigned long ultimoIntentoMqttMs = 0;
  bool ultimaSincronizacionExitosa = false;
  float ultimoPesoEnviado = 0.0f;         // Para el disparo rápido por cambios.
  uint16_t ultimoGasEnviado = 0;
  String bufferSerial = "";

  // Temporizadores (millis)
  unsigned long ultimaLecturaSensoresMs = 0;
  unsigned long ultimaSincronizacionMs = 0;
  unsigned long ultimoIntentoWifiMs = 0;
};

EstadoSistema estado;
HX711 balanza;
Adafruit_SSD1306 pantalla(ANCHO_OLED, ALTO_OLED, &Wire, -1);
WiFiClientSecure clienteTelegram;
UniversalTelegramBot botTelegram(TOKEN_BOT_TELEGRAM, clienteTelegram);
WiFiClient clienteRedMqtt;                 // TCP simple (puerto 1883)
PubSubClient clienteMqtt(clienteRedMqtt);

// ============================================================================
//  6. FUNCIONES AUXILIARES
// ============================================================================

// [CRITERIO 3] Corazón de la temporización no bloqueante.
/** true si ya pasó el intervalo desde la última ejecución (y la registra). */
bool tocaEjecutar(unsigned long& ultimaEjecucionMs, unsigned long intervaloMs) {
  const unsigned long ahora = millis();
  if (ahora - ultimaEjecucionMs < intervaloMs) {
    return false;
  }
  ultimaEjecucionMs = ahora;
  return true;
}

const char* nombreEstado(EstadoFruta estadoFruta) {
  switch (estadoFruta) {
    case EstadoFruta::Fresca: return "FRESCA";
    case EstadoFruta::Madura: return "MADURA";
    case EstadoFruta::Podrida: return "PODRIDA";
    default: return "ESPERA";
  }
}

const InformacionNutricional* buscarInformacionNutricional(const String& nombreFruta) {
  for (uint8_t i = 0; i < CANTIDAD_FRUTAS; i++) {
    if (nombreFruta.equalsIgnoreCase(TABLA_NUTRICIONAL[i].nombreFruta)) {
      return &TABLA_NUTRICIONAL[i];
    }
  }
  return nullptr;
}

bool textoTieneMarcador(const char* texto, const char* marcador) {
  return strstr(texto, marcador) != nullptr;
}

/** Límite de manchas para seguir siendo MADURA según la fruta detectada. */
float obtenerUmbralManchasMadura(const String& fruta) {
  return fruta == "Banano" ? UMBRAL_MANCHAS_MADURA_BANANO : UMBRAL_MANCHAS_MADURA;
}

/** Solo el banano madura "a la vista" (pecas cafés). En la manzana y la
 *  naranja una mancha café ya es pudrición y la madurez la detecta el gas. */
bool frutaMaduraSeVe(const String& fruta) {
  return fruta == "Banano";
}

// [OBJETIVO 3] [CRITERIO 6] Fusión de sensores -> estado de la fruta.
/** Reglas de estado: basta con que UN indicador supere su límite para subir
 *  el nivel de alerta (criterio conservador). Iguales a reglas_estado.py:
 *    1. Moho >= 8 %                                  -> PODRIDA
 *    2. Manzana/naranja con manchas >= 15 %          -> PODRIDA
 *    3. Gas < 1500 y manchas < 15 %                  -> FRESCA
 *    4. Gas < 2500 y manchas < 35 % (banano: 52 %)   -> MADURA
 *    5. Cualquier otro caso                          -> PODRIDA (no apta) */
EstadoFruta clasificarEstado(float pesoGramos, uint16_t gasAdc, float porcentajeManchas,
                             float porcentajeMoho, const String& fruta) {
  if (pesoGramos <= UMBRAL_PESO_MINIMO_G) {
    return EstadoFruta::Espera;
  }
  if (porcentajeMoho >= UMBRAL_MOHO_PODRIDA) {
    return EstadoFruta::Podrida;
  }
  if (!frutaMaduraSeVe(fruta) && porcentajeManchas >= UMBRAL_MANCHAS_FRESCA) {
    return EstadoFruta::Podrida;
  }
  if (gasAdc < UMBRAL_GAS_FRESCA && porcentajeManchas < UMBRAL_MANCHAS_FRESCA) {
    return EstadoFruta::Fresca;
  }
  if (gasAdc < UMBRAL_GAS_MADURA && porcentajeManchas < obtenerUmbralManchasMadura(fruta)) {
    return EstadoFruta::Madura;
  }
  return EstadoFruta::Podrida;
}

// ---------------------------------------------------------------- Actuadores
void escribirColorLed(bool rojoEncendido, bool verdeEncendido, bool azulEncendido) {
  // Cátodo común: HIGH en el ánodo de un canal = canal encendido.
  digitalWrite(PIN_LED_R, rojoEncendido ? HIGH : LOW);
  digitalWrite(PIN_LED_G, verdeEncendido ? HIGH : LOW);
  digitalWrite(PIN_LED_B, azulEncendido ? HIGH : LOW);
}

/** Apaga el buzzer de inmediato. Se llama siempre antes de cualquier
 *  operación de red bloqueante (POST a Render, Telegram) para que el sonido
 *  nunca se quede "pegado" mientras el ESP32 espera una respuesta. */
void apagarBuzzer() {
  noTone(PIN_BUZZER);
  estado.buzzer.estaSonando = false;
}

/** Emite UN pulso corto. tone() recibe también la duración: así el núcleo del
 *  ESP32 lo apaga por su cuenta aunque el loop estuviera ocupado. */
void emitirPitido(uint16_t frecuenciaHz, unsigned long duracionMs) {
  apagarBuzzer();
  tone(PIN_BUZZER, frecuenciaHz, duracionMs);
  estado.buzzer.estaSonando = true;
  estado.buzzer.finPitidoMs = millis() + duracionMs;
}

/** Sonido de cada estado: se llama SOLO cuando el estado cambia. */
void emitirPitidoDeEstado(EstadoFruta estadoFruta) {
  switch (estadoFruta) {
    case EstadoFruta::Fresca: emitirPitido(FRECUENCIA_FRESCA_HZ, DURACION_PITIDO_FRESCA_MS); break;
    case EstadoFruta::Madura: emitirPitido(FRECUENCIA_MADURA_HZ, DURACION_PITIDO_MADURA_MS); break;
    case EstadoFruta::Podrida: emitirPitido(FRECUENCIA_PODRIDA_HZ, DURACION_PITIDO_PODRIDA_MS); break;
    default: break;
  }
}

/** Apaga el pulso explícitamente con noTone() cuando se cumple su duración. */
void actualizarBuzzer() {
  if (estado.buzzer.estaSonando && millis() >= estado.buzzer.finPitidoMs) {
    apagarBuzzer();
  }
}

void actualizarLed() {
  const unsigned long ahora = millis();
  if (ahora < estado.finPruebaLedMs) {
    // Prueba del LED: rojo, verde, azul y blanco, 500 ms cada uno.
    const uint8_t paso = ((ahora - estado.inicioPruebaLedMs) / DURACION_PASO_PRUEBA_LED_MS) % 4;
    escribirColorLed(paso == 0 || paso == 3, paso == 1 || paso == 3, paso == 2 || paso == 3);
    return;
  }
  switch (estado.estadoActual) {
    case EstadoFruta::Fresca: escribirColorLed(false, true, false); break;       // Verde
    case EstadoFruta::Madura: escribirColorLed(true, true, false); break;        // Amarillo (R+G)
    case EstadoFruta::Podrida: escribirColorLed(true, false, false); break;  // Rojo
    default: escribirColorLed(false, false, true); break;                        // Azul (espera)
  }
}

// ---------------------------------------------------------------- Telegram
// [OBJETIVO 4] [CRITERIO 4] Envío directo opcional (apagado mientras el token no se configure).
/** Opcional: el ESP32 escribe DIRECTO a Telegram. Por defecto está apagado
 *  (token sin configurar) porque el bot del servidor ya envía la alerta con
 *  foto, y este envío HTTPS bloquea el loop unos segundos. */
void enviarAlertaTelegram() {
  if (textoTieneMarcador(TOKEN_BOT_TELEGRAM, "TU_TOKEN")) {
    return;  // Modo normal: la alerta viaja por MQTT al bot del servidor.
  }
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println(F("[Telegram] Sin Wi-Fi: no se pudo enviar la alerta."));
    return;
  }
  // Redacción técnica: el MQ-135 no es selectivo a etileno y la cámara solo
  // ve la superficie; por eso se habla de "indicadores" y no de certezas.
  String mensaje = "NutriVision - FRUTA PODRIDA: NO APTA PARA EL CONSUMO\n";
  mensaje += "Fruta: " + estado.frutaDetectada + "\n";
  mensaje += "Peso: " + String(estado.pesoGramos, 1) + " g\n";
  mensaje += "Manchas visibles en la cascara: " + String(estado.porcentajeManchas, 1) + " %\n";
  mensaje += "Moho: " + String(estado.porcentajeMoho, 1) + " %\n";
  mensaje += "Gas MQ-135: " + String(estado.gasAdc) + " ADC (" + String(estado.voltajeAdc, 2) + " V, indicador relativo)\n";
  mensaje += "Estado: PODRIDA (supera los umbrales experimentales del prototipo)\n";
  mensaje += "Sugerencia: descartarla y separarla de las demas frutas. ";
  mensaje += "Este aviso combina indicadores indirectos y no reemplaza la inspeccion directa.";

  apagarBuzzer();  // El envío HTTPS a Telegram bloquea unos segundos.
  const bool enviado = botTelegram.sendMessage(ID_CHAT_TELEGRAM, mensaje, "");
  Serial.println(enviado ? F("[Telegram] Alerta enviada.") : F("[Telegram] Error al enviar la alerta."));
}

void mostrarAlertaPorSerial() {
  Serial.println(F("=============== ALERTA NUTRIVISION ==============="));
  Serial.printf("Fruta: %s | Peso: %.1f g | Manchas: %.1f %% | Gas: %u ADC\n",
                estado.frutaDetectada.c_str(), estado.pesoGramos, estado.porcentajeManchas, estado.gasAdc);
  Serial.println(F("Estado PODRIDA: indicadores visuales y de gas sobre los umbrales."));
  Serial.println(F("=================================================="));
}

// ---------------------------------------------------------------- Comandos
/** Vacía la media móvil del peso: tras una tara no se mezclan lecturas
 *  viejas con las nuevas (evita un salto falso de estado y su pitido). */
void reiniciarMediaMovilPeso() {
  estado.indiceMuestraPeso = 0;
  estado.muestrasPesoValidas = 0;
}

// [OBJETIVO 3] Comandos remotos: tara, quitar_tara, buzzer, probar_led, reiniciar_alerta.
void ejecutarComandoRemoto(const String& comando) {
  Serial.printf("[Comando remoto] %s\n", comando.c_str());
  if (comando == "tara") {
    balanza.tare(MUESTRAS_PROMEDIO_HX711);  // El peso actual pasa a ser el nuevo cero.
    reiniciarMediaMovilPeso();
    estado.pesoGramos = 0.0f;
    estado.taraActiva = true;
  } else if (comando == "quitar_tara") {
    // Vuelve al cero original: la báscula mide otra vez el peso completo.
    // (Una tara con la fruta encima ya no deja la báscula "pegada" en 0.)
    balanza.set_offset(estado.offsetInicialBalanza);
    reiniciarMediaMovilPeso();
    estado.taraActiva = false;
  } else if (comando == "buzzer") {
    emitirPitido(FRECUENCIA_PRUEBA_HZ, DURACION_PITIDO_PRUEBA_MS);
  } else if (comando == "probar_led") {
    estado.inicioPruebaLedMs = millis();
    estado.finPruebaLedMs = estado.inicioPruebaLedMs + DURACION_PRUEBA_LED_MS;
  } else if (comando == "reiniciar_alerta") {
    estado.alertaEnviada = false;
  } else {
    Serial.println(F("[Comando remoto] Desconocido: ignorado."));
  }
}

void aplicarDatosDeVision(const String& fruta, float porcentajeManchas, float porcentajeMoho, const char* origen) {
  estado.frutaDetectada = fruta;
  estado.porcentajeManchas = porcentajeManchas;
  estado.porcentajeMoho = porcentajeMoho;
  Serial.printf("[Vision:%s] Fruta=%s Manchas=%.1f %% Moho=%.1f %%\n", origen, fruta.c_str(),
                porcentajeManchas, porcentajeMoho);
}

// [CRITERIO 7] Respaldo sin servidor: la fruta se escribe por el monitor serial.
void procesarLineaSerial(const String& linea) {
  if (linea == "1") { aplicarDatosDeVision("Manzana", estado.porcentajeManchas, estado.porcentajeMoho, "SERIAL"); return; }
  if (linea == "2") { aplicarDatosDeVision("Banano", estado.porcentajeManchas, estado.porcentajeMoho, "SERIAL"); return; }
  if (linea == "3") { aplicarDatosDeVision("Naranja", estado.porcentajeManchas, estado.porcentajeMoho, "SERIAL"); return; }

  if (linea.startsWith("{")) {
    JsonDocument documento;
    if (deserializeJson(documento, linea)) {
      Serial.println(F("[Serial] JSON invalido. Ejemplo: {\"fruta\":\"Banano\",\"manchas\":40.0,\"moho\":0}"));
      return;
    }
    const String fruta = documento["fruta"] | estado.frutaDetectada.c_str();
    const float manchas = documento["manchas"] | estado.porcentajeManchas;
    const float moho = documento["moho"] | estado.porcentajeMoho;
    aplicarDatosDeVision(fruta, manchas, moho, "SERIAL");
    return;
  }
  Serial.println(F("[Serial] Use 1=Manzana, 2=Banano, 3=Naranja o {\"fruta\":\"Banano\",\"manchas\":40.0,\"moho\":0}"));
}

// ---------------------------------------------------------------- Wi-Fi
void conectarWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(NOMBRE_RED_WIFI, CLAVE_RED_WIFI, CANAL_WIFI_WOKWI);  // Canal 6 de Wokwi.
  Serial.print(F("Conectando a Wi-Fi"));
  const unsigned long inicio = millis();
  // Única espera bloqueante del programa: ocurre solo una vez en setup().
  while (WiFi.status() != WL_CONNECTED && millis() - inicio < TIEMPO_MAXIMO_CONEXION_WIFI_MS) {
    delay(PAUSA_PUNTO_CONEXION_WIFI_MS);
    Serial.print('.');
  }
  Serial.println(WiFi.status() == WL_CONNECTED ? F(" conectado.") : F(" sin conexion (se reintentara)."));
}

void mantenerWifi() {
  if (WiFi.status() == WL_CONNECTED) {
    return;
  }
  if (tocaEjecutar(estado.ultimoIntentoWifiMs, INTERVALO_REINTENTO_WIFI_MS)) {
    Serial.println(F("[Wi-Fi] Reintentando conexion..."));
    WiFi.reconnect();
  }
}

// ============================================================================
//  7. FUNCIONES PRINCIPALES DEL LOOP (una responsabilidad cada una)
// ============================================================================

/** Lee el monitor serial sin bloquear (carácter a carácter hasta '\n'). */
void leerComandosSerial() {
  while (Serial.available() > 0) {
    const char caracter = static_cast<char>(Serial.read());
    if (caracter == '\n' || caracter == '\r') {
      estado.bufferSerial.trim();
      if (estado.bufferSerial.length() > 0) {
        procesarLineaSerial(estado.bufferSerial);
      }
      estado.bufferSerial = "";
    } else {
      estado.bufferSerial += caracter;
    }
  }
}

// [CRITERIO 3] Media móvil no bloqueante (reemplaza get_units(5), que congelaba ~0,5 s).
/** Media móvil: guarda la muestra nueva en un buffer circular y promedia. */
float agregarMuestraPeso(float muestraGramos) {
  estado.muestrasPeso[estado.indiceMuestraPeso] = muestraGramos;
  estado.indiceMuestraPeso = (estado.indiceMuestraPeso + 1) % MUESTRAS_PROMEDIO_HX711;
  if (estado.muestrasPesoValidas < MUESTRAS_PROMEDIO_HX711) {
    estado.muestrasPesoValidas++;
  }
  float suma = 0.0f;
  for (uint8_t i = 0; i < estado.muestrasPesoValidas; i++) {
    suma += estado.muestrasPeso[i];
  }
  return suma / estado.muestrasPesoValidas;
}

// [OBJETIVO 1] Lectura de los sensores: HX711 (peso) y MQ-135 (gas).
/** Cada 100 ms: peso (media móvil de 5 muestras) y gas (ADC de 12 bits).
 *  is_ready() evita esperar: si el HX711 aún no tiene dato, se usa el anterior. */
void leerSensores() {
  if (!tocaEjecutar(estado.ultimaLecturaSensoresMs, INTERVALO_SENSORES_MS)) {
    return;
  }
  if (balanza.is_ready()) {
    // Sin recortar a 0: después de una tara, retirar peso da un valor
    // negativo (como en una báscula real) y así se entiende qué pasó.
    estado.pesoGramos = agregarMuestraPeso(balanza.get_units(1));
  }
  estado.gasAdc = analogRead(PIN_MQ135_AO);
  // Voltaje en el pin del ESP32 (después del divisor en el prototipo real).
  estado.voltajeAdc = estado.gasAdc * VOLTAJE_REFERENCIA_ADC / VALOR_MAXIMO_ADC;
}

// ---------------------------------------------------------------- MQTT
// [OBJETIVO 3] [CRITERIO 2] Recibe la fruta que reconoció la red neuronal del servidor.
/** Se ejecuta cuando llega un mensaje a un tema suscrito (visión o comandos). */
void alRecibirMensajeMqtt(char* tema, byte* contenido, unsigned int longitud) {
  JsonDocument mensaje;
  if (deserializeJson(mensaje, reinterpret_cast<const char*>(contenido), longitud)) {
    Serial.println(F("[MQTT] Mensaje JSON invalido: ignorado."));
    return;
  }
  if (strcmp(tema, TEMA_COMANDOS) == 0) {
    ejecutarComandoRemoto(mensaje["comando"] | "");
    return;
  }
  if (strcmp(tema, TEMA_VISION) == 0) {
    // Se aplica solo si es un análisis NUEVO (versión distinta): así una fruta
    // elegida a mano por el serial no se sobrescribe con un mensaje repetido.
    const long version = mensaje["version"] | 0L;
    if (version != estado.ultimaVersionVision) {
      estado.ultimaVersionVision = version;
      aplicarDatosDeVision(mensaje["fruta"] | "Ninguna", mensaje["porcentaje_manchas"] | 0.0f,
                           mensaje["porcentaje_moho"] | 0.0f, "MQTT");
    }
  }
}

/** Conecta al broker sin trabar el loop: si falla, reintenta en 3 s. */
void mantenerMqtt() {
  if (WiFi.status() != WL_CONNECTED) {
    return;
  }
  if (clienteMqtt.connected()) {
    clienteMqtt.loop();  // Atiende los mensajes entrantes y el keepalive.
    return;
  }
  if (!tocaEjecutar(estado.ultimoIntentoMqttMs, INTERVALO_REINTENTO_MQTT_MS)) {
    return;
  }
  // Id único: en Wokwi todas las placas tienen la MISMA MAC, por eso se agrega
  // un número aleatorio. Si dos clientes usan el mismo id, el broker expulsa a uno.
  const String idCliente = "nutrivision-esp32-" + String(esp_random() & 0xFFFFFF, HEX);
  // "Última voluntad" (LWT): si el ESP32 se cae, el broker publica "offline"
  // en su nombre y el servidor lo sabe al instante.
  const bool conectado = clienteMqtt.connect(idCliente.c_str(), nullptr, nullptr,
                                             TEMA_PRESENCIA, 1, true, "offline");
  if (!conectado) {
    Serial.printf("[MQTT] Sin conexion con el broker (estado %d). Respaldo HTTP activo.\n", clienteMqtt.state());
    return;
  }
  clienteMqtt.publish(TEMA_PRESENCIA, "online", true);
  clienteMqtt.subscribe(TEMA_VISION, 1);
  clienteMqtt.subscribe(TEMA_COMANDOS, 1);
  estado.ultimaPublicacionMqttMs = 0;  // Publica la primera lectura de inmediato.
  Serial.println(F("[MQTT] Conectado: telemetria en tiempo real."));
}

/** Publica peso, gas y estado: en cuanto cambian o, como mínimo, 1 vez/s. */
void publicarTelemetriaMqtt() {
  if (!clienteMqtt.connected()) {
    return;
  }
  const unsigned long transcurridoMs = millis() - estado.ultimaPublicacionMqttMs;
  const bool cambioPeso = fabsf(estado.pesoGramos - estado.ultimoPesoPublicadoMqtt) > CAMBIO_PESO_MQTT_G;
  const bool cambioGas = abs(static_cast<int>(estado.gasAdc) - estado.ultimoGasPublicadoMqtt) > CAMBIO_GAS_MQTT_ADC;
  const bool hayCambio = cambioPeso || cambioGas || estado.estadoActual != estado.estadoAnterior;
  const bool tocaPorCambio = hayCambio && transcurridoMs >= INTERVALO_MINIMO_MQTT_MS;
  if (!tocaPorCambio && transcurridoMs < INTERVALO_LATIDO_MQTT_MS) {
    return;
  }
  JsonDocument telemetria;
  telemetria["peso_gramos"] = roundf(estado.pesoGramos * 10.0f) / 10.0f;
  telemetria["gas_adc"] = estado.gasAdc;
  telemetria["voltaje_adc"] = roundf(estado.voltajeAdc * 1000.0f) / 1000.0f;
  telemetria["estado_esp32"] = nombreEstado(estado.estadoActual);
  telemetria["alerta_enviada"] = estado.alertaEnviada;
  telemetria["fruta"] = estado.frutaDetectada;
  telemetria["tara_activa"] = estado.taraActiva;
  char cuerpo[TAMANO_BUFFER_MQTT];
  const size_t longitud = serializeJson(telemetria, cuerpo, sizeof(cuerpo));
  clienteMqtt.publish(TEMA_TELEMETRIA, reinterpret_cast<const uint8_t*>(cuerpo), longitud, false);
  estado.ultimaPublicacionMqttMs = millis();
  estado.ultimoPesoPublicadoMqtt = estado.pesoGramos;
  estado.ultimoGasPublicadoMqtt = estado.gasAdc;
}

// [OBJETIVO 4] Publica la alerta PODRIDA; el bot del servidor la reenvía al celular.
/** Avisa al bot de Telegram del servidor que el ESP32 activó la alarma. */
void publicarAlertaMqtt() {
  if (!clienteMqtt.connected()) {
    return;
  }
  JsonDocument alerta;
  alerta["fruta"] = estado.frutaDetectada;
  alerta["peso_gramos"] = roundf(estado.pesoGramos * 10.0f) / 10.0f;
  alerta["gas_adc"] = estado.gasAdc;
  alerta["porcentaje_manchas"] = estado.porcentajeManchas;
  alerta["porcentaje_moho"] = estado.porcentajeMoho;
  alerta["estado"] = "PODRIDA";
  char cuerpo[TAMANO_BUFFER_MQTT];
  const size_t longitud = serializeJson(alerta, cuerpo, sizeof(cuerpo));
  clienteMqtt.publish(TEMA_ALERTAS, reinterpret_cast<const uint8_t*>(cuerpo), longitud, false);
}

/** true si el peso o el gas cambiaron lo suficiente desde el último envío. */
bool hayCambioImportanteEnSensores() {
  const bool cambioPeso = fabsf(estado.pesoGramos - estado.ultimoPesoEnviado) > CAMBIO_PESO_PARA_ENVIO_G;
  const int diferenciaGas = static_cast<int>(estado.gasAdc) - static_cast<int>(estado.ultimoGasEnviado);
  const bool cambioGas = abs(diferenciaGas) > CAMBIO_GAS_PARA_ENVIO_ADC;
  return cambioPeso || cambioGas;
}

/** Decide si toca enviar: cada 2 s, o desde los 0,8 s si hubo un cambio importante. */
bool tocaSincronizar() {
  const unsigned long transcurridoMs = millis() - estado.ultimaSincronizacionMs;
  if (transcurridoMs >= INTERVALO_SINCRONIZACION_MS) {
    return true;
  }
  return transcurridoMs >= INTERVALO_MINIMO_SINCRONIZACION_MS && hayCambioImportanteEnSensores();
}

// [CRITERIO 7] Respaldo HTTP hacia /api/esp32/sincronizar (Render).
/** RESPALDO HTTP: POST con la telemetría; aplica la visión y los comandos.
 *  Solo se usa si MQTT está caído (con MQTT todo llega en tiempo real). */
void sincronizarConServidor() {
  mantenerWifi();
  if (!estado.servidorConfigurado || WiFi.status() != WL_CONNECTED || clienteMqtt.connected()) {
    return;
  }
  // Si hay un pitido en curso (máx. 0,25 s) se espera a que termine, para no
  // cortarlo; luego se envía.
  if (estado.buzzer.estaSonando || !tocaSincronizar()) {
    return;
  }
  estado.ultimoPesoEnviado = estado.pesoGramos;
  estado.ultimoGasEnviado = estado.gasAdc;

  JsonDocument telemetria;
  telemetria["peso_gramos"] = estado.pesoGramos;
  telemetria["gas_adc"] = estado.gasAdc;
  telemetria["voltaje_adc"] = estado.voltajeAdc;
  telemetria["estado_esp32"] = nombreEstado(estado.estadoActual);
  telemetria["alerta_enviada"] = estado.alertaEnviada;
  telemetria["tara_activa"] = estado.taraActiva;
  String cuerpoPeticion;
  serializeJson(telemetria, cuerpoPeticion);

  // HTTPS hacia Render: setInsecure() omite la verificación del certificado
  // (aceptable en un prototipo académico; en producción se fija el CA raíz).
  // Los clientes son "static" para REUTILIZAR la conexión (keep-alive): abrir
  // una sesión TLS nueva en cada envío bloquearía el ESP32 cerca de 1 s.
  static WiFiClientSecure clienteSeguro;
  static WiFiClient clientePlano;
  HTTPClient peticion;
  peticion.setReuse(true);
  const bool usaHttps = strncmp(URL_SERVIDOR, "https", 5) == 0;
  if (usaHttps) {
    clienteSeguro.setInsecure();
    peticion.begin(clienteSeguro, URL_SERVIDOR);
  } else {
    peticion.begin(clientePlano, URL_SERVIDOR);
  }
  peticion.setConnectTimeout(TIEMPO_ESPERA_HTTP_MS);  // Conexión + saludo TLS.
  peticion.setTimeout(TIEMPO_ESPERA_HTTP_MS);         // Espera de la respuesta.
  peticion.addHeader("Content-Type", "application/json");

  apagarBuzzer();  // Nunca dejar el buzzer sonando mientras se espera a Render.
  const int codigoHttp = peticion.POST(cuerpoPeticion);
  // El intervalo se cuenta desde que TERMINA la petición: si Render tarda,
  // el siguiente envío no sale encima del anterior.
  estado.ultimaSincronizacionMs = millis();
  estado.ultimaSincronizacionExitosa = (codigoHttp == 200);
  if (codigoHttp != 200) {
    Serial.printf("[HTTP] Error de sincronizacion: %d\n", codigoHttp);
    peticion.end();
    // Tras un -1 o -5 la conexión reutilizada queda inservible: se cierra para
    // que el próximo envío abra una limpia.
    clienteSeguro.stop();
    clientePlano.stop();
    return;
  }

  JsonDocument respuesta;
  const DeserializationError errorJson = deserializeJson(respuesta, peticion.getString());
  peticion.end();
  if (errorJson) {
    Serial.println(F("[HTTP] Respuesta JSON invalida."));
    return;
  }

  // Solo se aplica la visión del servidor cuando CAMBIA: así una fruta
  // elegida a mano por el serial no se sobrescribe en cada sincronización.
  const String frutaServidor = respuesta["fruta"] | "Ninguna";
  const float manchasServidor = respuesta["porcentaje_manchas"] | 0.0f;
  const bool visionNueva = frutaServidor != estado.ultimaFrutaServidor
                           || manchasServidor != estado.ultimasManchasServidor;
  if (frutaServidor != "Ninguna" && visionNueva) {
    aplicarDatosDeVision(frutaServidor, manchasServidor, respuesta["porcentaje_moho"] | 0.0f, "SERVIDOR");
  }
  estado.ultimaFrutaServidor = frutaServidor;
  estado.ultimasManchasServidor = manchasServidor;

  // Confirmación corta: Wokwi y Render están conectados.
  Serial.printf("[HTTP] OK -> Peso: %.0fg | Gas: %u | Fruta: %s\n",
                estado.pesoGramos, estado.gasAdc, estado.frutaDetectada.c_str());

  for (JsonVariant comando : respuesta["comandos"].as<JsonArray>()) {
    ejecutarComandoRemoto(comando.as<String>());
  }
}

// [OBJETIVO 3] [CRITERIO 10] Nutrición + estado + bandera antispam (una alerta por evento).
/** Calorías, azúcares y estado; detecta cambios de estado y alertas. */
void calcularNutrientesYEstado() {
  const InformacionNutricional* informacion = buscarInformacionNutricional(estado.frutaDetectada);
  const bool hayFrutaSobreBascula = estado.pesoGramos > UMBRAL_PESO_MINIMO_G;

  if (informacion != nullptr && hayFrutaSobreBascula) {
    // cantidad = (peso / 100 g) × contenido por 100 g
    const float factorPorcion = estado.pesoGramos / 100.0f;
    estado.caloriasEstimadas = factorPorcion * informacion->caloriasPor100g;
    estado.azucaresEstimados = factorPorcion * informacion->azucaresPor100g;
  } else {
    estado.caloriasEstimadas = 0.0f;
    estado.azucaresEstimados = 0.0f;
  }

  estado.estadoAnterior = estado.estadoActual;
  estado.estadoActual = clasificarEstado(
      estado.pesoGramos, estado.gasAdc, estado.porcentajeManchas, estado.porcentajeMoho, estado.frutaDetectada);

  // El pitido suena UNA sola vez, en el instante en que cambia el estado
  // (p. ej. estadoAnterior != PODRIDA y estadoActual == PODRIDA);
  // mientras el estado se mantiene, el buzzer queda en silencio.
  if (estado.estadoActual != estado.estadoAnterior) {
    emitirPitidoDeEstado(estado.estadoActual);
    Serial.printf("[Estado] %s -> %s\n", nombreEstado(estado.estadoAnterior), nombreEstado(estado.estadoActual));
  }
  // Al retirar la fruta termina el "evento": la próxima podrá alertar.
  if (!hayFrutaSobreBascula) {
    estado.alertaEnviada = false;
  }
  if (estado.estadoActual == EstadoFruta::Podrida && !estado.alertaEnviada) {
    estado.alertaPendiente = true;
    estado.alertaEnviada = true;  // Bandera antispam: una sola alerta por evento.
  }
}

// [OBJETIVO 3] Actuadores: LED RGB, buzzer y envío de la alerta.
/** LED, buzzer y alerta pendiente (Telegram + respaldo serial). */
void controlarActuadores() {
  actualizarLed();
  actualizarBuzzer();
  if (estado.alertaPendiente) {
    estado.alertaPendiente = false;
    mostrarAlertaPorSerial();
    publicarAlertaMqtt();    // El bot del servidor la reenvía a Telegram.
    enviarAlertaTelegram();  // Solo si se configuró el token en el firmware.
  }
}

/** Texto de conexión de la esquina de la OLED. */
const __FlashStringHelper* textoConexion() {
  if (WiFi.status() != WL_CONNECTED) {
    return F("SinRed");
  }
  if (clienteMqtt.connected()) {
    return F("MQTT");
  }
  return estado.ultimaSincronizacionExitosa ? F("HTTP") : F("WiFi");
}

// [OBJETIVO 3] Pantalla OLED: fruta, peso, gas, manchas, nutrición y estado.
/** Redibuja la OLED con la última lectura (cada 250 ms). */
void actualizarPantallaOLED() {
  static unsigned long ultimoDibujoMs = 0;
  if (!tocaEjecutar(ultimoDibujoMs, INTERVALO_PANTALLA_MS)) {
    return;
  }
  pantalla.clearDisplay();
  pantalla.setTextSize(1);
  pantalla.setTextColor(SSD1306_WHITE);

  pantalla.setCursor(0, 0);
  pantalla.print(F("NutriVision"));
  if (estado.taraActiva) {
    pantalla.setCursor(68, 0);
    pantalla.print(F("TARA"));
  }
  // Texto de conexión alineado a la derecha (6 px por carácter).
  const __FlashStringHelper* conexion = textoConexion();
  pantalla.setCursor(ANCHO_OLED - 6 * strlen_P(reinterpret_cast<const char*>(conexion)), 0);
  pantalla.print(conexion);
  pantalla.drawFastHLine(0, 10, ANCHO_OLED, SSD1306_WHITE);

  if (estado.estadoActual == EstadoFruta::Espera) {
    pantalla.setCursor(0, 16);
    pantalla.print(F("Coloque una fruta"));
    pantalla.setCursor(0, 30);
    pantalla.printf("Peso: %.1f g", estado.pesoGramos);
    pantalla.setCursor(0, 42);
    pantalla.printf("Gas : %u ADC", estado.gasAdc);
  } else {
    pantalla.setCursor(0, 14);
    pantalla.printf("%s %.1fg", estado.frutaDetectada.c_str(), estado.pesoGramos);
    pantalla.setCursor(0, 24);
    pantalla.printf("G:%u M:%.0f%% Moho:%.0f%%", estado.gasAdc, estado.porcentajeManchas, estado.porcentajeMoho);
    pantalla.setCursor(0, 34);
    pantalla.printf("%.0fkcal %.1fg azucar", estado.caloriasEstimadas, estado.azucaresEstimados);
    // Estado en video inverso para que se lea de lejos.
    pantalla.fillRect(0, 48, ANCHO_OLED, 16, SSD1306_WHITE);
    pantalla.setTextColor(SSD1306_BLACK);
    pantalla.setCursor(4, 52);
    pantalla.print(nombreEstado(estado.estadoActual));
    if (estado.estadoActual == EstadoFruta::Podrida) {
      pantalla.print(F(" - NO APTA"));  // No apta para el consumo.
    }
  }
  pantalla.display();
}

// ============================================================================
//  8. SETUP Y LOOP
// ============================================================================
void setup() {
  Serial.begin(115200);

  pinMode(PIN_LED_R, OUTPUT);
  pinMode(PIN_LED_G, OUTPUT);
  pinMode(PIN_LED_B, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_MQ135_AO, INPUT);
  escribirColorLed(false, false, true);

  analogReadResolution(RESOLUCION_ADC_BITS);
  analogSetPinAttenuation(PIN_MQ135_AO, ADC_11db);  // Rango de entrada ~0-3,3 V.

  Wire.begin(PIN_OLED_SDA, PIN_OLED_SCL);
  if (!pantalla.begin(SSD1306_SWITCHCAPVCC, DIRECCION_OLED)) {
    Serial.println(F("[OLED] No se encontro la pantalla en 0x3C."));
  }
  pantalla.setTextWrap(false);
  pantalla.clearDisplay();
  pantalla.setTextColor(SSD1306_WHITE);
  pantalla.setCursor(0, 0);
  pantalla.print(F("NutriVision IoT"));
  pantalla.setCursor(0, 16);
  pantalla.print(F("Iniciando..."));
  pantalla.display();

  balanza.begin(PIN_HX711_DT, PIN_HX711_SCK);
  balanza.set_scale(FACTOR_ESCALA_WOKWI);
  balanza.tare(MUESTRAS_TARA_INICIAL);  // Tara con el plato vacío.
  estado.offsetInicialBalanza = balanza.get_offset();  // Cero original para "quitar_tara".

  conectarWifi();
  clienteTelegram.setCACert(TELEGRAM_CERTIFICATE_ROOT);
  clienteMqtt.setServer(BROKER_MQTT, PUERTO_MQTT);
  clienteMqtt.setCallback(alRecibirMensajeMqtt);
  clienteMqtt.setBufferSize(TAMANO_BUFFER_MQTT);
  clienteMqtt.setKeepAlive(SEGUNDOS_KEEPALIVE_MQTT);
  clienteMqtt.setSocketTimeout(SEGUNDOS_TIMEOUT_SOCKET_MQTT);
  mantenerMqtt();
  estado.servidorConfigurado = !textoTieneMarcador(URL_SERVIDOR, "TU-APP");
  if (!estado.servidorConfigurado) {
    Serial.println(F("[HTTP] URL_SERVIDOR sin configurar: modo respaldo por monitor serial."));
  }
  Serial.println(F("Listo. Serial: 1=Manzana 2=Banano 3=Naranja o {\"fruta\":\"Banano\",\"manchas\":40}"));
}

// [OBJETIVO 3] [CRITERIO 3] Loop no bloqueante: cada función hace UNA cosa y regresa.
void loop() {
  leerComandosSerial();
  leerSensores();
  mantenerMqtt();             // Recibe visión y comandos al instante.
  sincronizarConServidor();   // Respaldo HTTP (solo si MQTT está caído).
  calcularNutrientesYEstado();
  publicarTelemetriaMqtt();   // Después de calcular: lleva el estado actualizado.
  controlarActuadores();
  actualizarPantallaOLED();
}
