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
 * ----------------------------------------------------------------------------
 *  ¿Qué hace?
 *    1. Pesa la fruta (celda de carga + HX711) y lee el gas (MQ-135, en Wokwi
 *       un potenciómetro en GPIO34).
 *    2. Cada 2 s (o a los 0,8 s si el peso o el gas cambian bastante) envía
 *       la telemetría al servidor Flask por HTTP REST
 *       (POST /api/esp32/sincronizar) y recibe la fruta reconocida por la
 *       red neuronal, el % de manchas y los comandos remotos.
 *    3. Calcula calorías, azúcares y el estado (FRESCA / MADURA / SOBREMADURA)
 *       con las MISMAS reglas que usa el servidor.
 *    4. Muestra todo en la OLED, colorea el LED RGB, suena el buzzer y, en
 *       SOBREMADURA, envía una alerta a Telegram (una sola vez por evento).
 *    5. Respaldo sin servidor: por el monitor serial se puede escribir
 *       1 (Manzana), 2 (Banano), 3 (Naranja) o un JSON
 *       {"fruta":"Banano","manchas":40.0}
 * ============================================================================
 */

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <HX711.h>
#include <ArduinoJson.h>
#include <UniversalTelegramBot.h>

// ============================================================================
//  1. CONFIGURACIÓN DEL USUARIO
//     La URL ya apunta al servidor desplegado en Render. Para recibir alertas
//     en Telegram, reemplace el token y el chat ID SOLO en la copia de Wokwi
//     (nunca en el repositorio público).
// ============================================================================
constexpr const char* URL_SERVIDOR = "https://nutrivision-iot.onrender.com/api/esp32/sincronizar";
constexpr const char* TOKEN_BOT_TELEGRAM = "TU_TOKEN_DE_BOTFATHER";
constexpr const char* ID_CHAT_TELEGRAM = "TU_CHAT_ID";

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

// MQ-135 (en Wokwi: potenciómetro). GPIO34 = ADC1_CH6.
// ¿Por qué ADC1? El ADC2 del ESP32 lo usa el radio Wi-Fi: con Wi-Fi activo,
// analogRead() en pines de ADC2 falla. ADC1 funciona siempre.
// En el prototipo físico el MQ-135 se alimenta a 5 V y su salida pasa por un
// divisor 10 kΩ / 18 kΩ: 5 V × 18/(10+18) ≈ 3,21 V < 3,3 V, protegiendo el pin.
constexpr uint8_t PIN_MQ135_AO = 34;

// LED RGB de cátodo común: cada canal lleva una resistencia de 220 Ω en serie
// para limitar la corriente del LED y del GPIO (≈ 5-6 mA por canal).
constexpr uint8_t PIN_LED_R = 25;
constexpr uint8_t PIN_LED_G = 26;
constexpr uint8_t PIN_LED_B = 27;

// Buzzer pasivo (necesita una señal con frecuencia: tone()).
// En hardware real se maneja con un transistor 2N2222 y 1 kΩ en la base:
// el GPIO solo aporta ~3 mA de base y la corriente del buzzer la da la fuente.
constexpr uint8_t PIN_BUZZER = 23;

// ============================================================================
//  3. PARÁMETROS DE MEDICIÓN Y UMBRALES (idénticos a reglas_estado.py)
// ============================================================================
constexpr float FACTOR_ESCALA_WOKWI = 0.42f;      // Propio de Wokwi; calibrar con masas patrón en hardware real.
constexpr uint8_t MUESTRAS_PROMEDIO_HX711 = 5;    // Promediar 5 lecturas atenúa el ruido y las vibraciones.
constexpr uint8_t MUESTRAS_TARA_INICIAL = 10;

constexpr uint8_t RESOLUCION_ADC_BITS = 12;       // Códigos de 0 a 4095.
constexpr uint16_t VALOR_MAXIMO_ADC = 4095;
constexpr float VOLTAJE_REFERENCIA_ADC = 3.3f;

constexpr float UMBRAL_PESO_MINIMO_G = 10.0f;     // Menos de 10 g = báscula vacía.
constexpr uint16_t UMBRAL_GAS_FRESCA = 1500;
constexpr uint16_t UMBRAL_GAS_MADURA = 2500;
constexpr float UMBRAL_MANCHAS_FRESCA = 15.0f;
constexpr float UMBRAL_MANCHAS_MADURA = 35.0f;
// El banano se llena de pecas al madurar: tolera más manchas antes de SOBREMADURA.
constexpr float UMBRAL_MANCHAS_MADURA_BANANO = 52.0f;

// Tiempos no bloqueantes con millis(): el loop nunca se detiene esperando.
constexpr unsigned long INTERVALO_SENSORES_MS = 500;
// Sincronización con Render:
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

// Buzzer: UN solo pulso corto por evento (nunca más de 0,25 s ni en bucle).
// Cada estado se distingue por su frecuencia y su duración. Mismos valores
// que usa la interfaz web.
constexpr uint16_t FRECUENCIA_FRESCA_HZ = 1200;
constexpr uint16_t FRECUENCIA_MADURA_HZ = 1500;
constexpr uint16_t FRECUENCIA_SOBREMADURA_HZ = 2000;
constexpr uint16_t FRECUENCIA_PRUEBA_HZ = 2000;
constexpr unsigned long DURACION_PITIDO_FRESCA_MS = 120;
constexpr unsigned long DURACION_PITIDO_MADURA_MS = 150;
constexpr unsigned long DURACION_PITIDO_SOBREMADURA_MS = 250;
constexpr unsigned long DURACION_PITIDO_PRUEBA_MS = 200;

// ============================================================================
//  4. TABLA NUTRICIONAL (por cada 100 g, referencia USDA FoodData Central)
// ============================================================================
struct InformacionNutricional {
  const char* nombreFruta;
  float caloriasPor100g;
  float azucaresPor100g;
};

constexpr InformacionNutricional TABLA_NUTRICIONAL[] = {
  {"Manzana", 52.0f, 10.4f},
  {"Banano", 89.0f, 12.2f},
  {"Naranja", 47.0f, 9.4f},
};
constexpr uint8_t CANTIDAD_FRUTAS = sizeof(TABLA_NUTRICIONAL) / sizeof(TABLA_NUTRICIONAL[0]);

// ============================================================================
//  5. ESTADO GLOBAL ORGANIZADO
// ============================================================================
enum class EstadoFruta { Espera, Fresca, Madura, Sobremadura };

struct PitidoBuzzer {
  bool estaSonando = false;
  unsigned long finPitidoMs = 0;
};

struct EstadoSistema {
  // Mediciones
  float pesoGramos = 0.0f;
  uint16_t gasAdc = 0;
  float voltajeAdc = 0.0f;

  // Visión artificial (llega del servidor o del monitor serial)
  String frutaDetectada = "Ninguna";
  float porcentajeManchas = 0.0f;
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

  // Comunicación
  bool servidorConfigurado = false;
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

// ============================================================================
//  6. FUNCIONES AUXILIARES
// ============================================================================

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
    case EstadoFruta::Sobremadura: return "SOBREMADURA";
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

/** Reglas de estado: basta con que UN indicador supere su límite para subir
 *  el nivel de alerta (criterio conservador). Iguales a reglas_estado.py. */
EstadoFruta clasificarEstado(float pesoGramos, uint16_t gasAdc, float porcentajeManchas, const String& fruta) {
  if (pesoGramos <= UMBRAL_PESO_MINIMO_G) {
    return EstadoFruta::Espera;
  }
  if (gasAdc < UMBRAL_GAS_FRESCA && porcentajeManchas < UMBRAL_MANCHAS_FRESCA) {
    return EstadoFruta::Fresca;
  }
  if (gasAdc < UMBRAL_GAS_MADURA && porcentajeManchas < obtenerUmbralManchasMadura(fruta)) {
    return EstadoFruta::Madura;
  }
  return EstadoFruta::Sobremadura;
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
    case EstadoFruta::Sobremadura: emitirPitido(FRECUENCIA_SOBREMADURA_HZ, DURACION_PITIDO_SOBREMADURA_MS); break;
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
    const uint8_t paso = ((ahora - estado.inicioPruebaLedMs) / 500) % 4;
    escribirColorLed(paso == 0 || paso == 3, paso == 1 || paso == 3, paso == 2 || paso == 3);
    return;
  }
  switch (estado.estadoActual) {
    case EstadoFruta::Fresca: escribirColorLed(false, true, false); break;       // Verde
    case EstadoFruta::Madura: escribirColorLed(true, true, false); break;        // Amarillo (R+G)
    case EstadoFruta::Sobremadura: escribirColorLed(true, false, false); break;  // Rojo
    default: escribirColorLed(false, false, true); break;                        // Azul (espera)
  }
}

// ---------------------------------------------------------------- Telegram
void enviarAlertaTelegram() {
  if (textoTieneMarcador(TOKEN_BOT_TELEGRAM, "TU_TOKEN")) {
    Serial.println(F("[Telegram] Sin token configurado: alerta mostrada solo por serial."));
    return;
  }
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println(F("[Telegram] Sin Wi-Fi: no se pudo enviar la alerta."));
    return;
  }
  // Redacción técnica: el MQ-135 no es selectivo a etileno y la cámara solo
  // ve la superficie; por eso se habla de "indicadores" y no de certezas.
  String mensaje = "NutriVision - Aviso de deterioro avanzado\n";
  mensaje += "Fruta: " + estado.frutaDetectada + "\n";
  mensaje += "Peso: " + String(estado.pesoGramos, 1) + " g\n";
  mensaje += "Manchas visibles en la cascara: " + String(estado.porcentajeManchas, 1) + " %\n";
  mensaje += "Gas MQ-135: " + String(estado.gasAdc) + " ADC (" + String(estado.voltajeAdc, 2) + " V, indicador relativo)\n";
  mensaje += "Estado: SOBREMADURA (supera los umbrales experimentales del prototipo)\n";
  mensaje += "Sugerencia: revisar olor, textura y aspecto antes de consumirla. ";
  mensaje += "Este aviso combina indicadores indirectos y no reemplaza la inspeccion directa.";

  apagarBuzzer();  // El envío HTTPS a Telegram bloquea unos segundos.
  const bool enviado = botTelegram.sendMessage(ID_CHAT_TELEGRAM, mensaje, "");
  Serial.println(enviado ? F("[Telegram] Alerta enviada.") : F("[Telegram] Error al enviar la alerta."));
}

void mostrarAlertaPorSerial() {
  Serial.println(F("=============== ALERTA NUTRIVISION ==============="));
  Serial.printf("Fruta: %s | Peso: %.1f g | Manchas: %.1f %% | Gas: %u ADC\n",
                estado.frutaDetectada.c_str(), estado.pesoGramos, estado.porcentajeManchas, estado.gasAdc);
  Serial.println(F("Estado SOBREMADURA: indicadores visuales y de gas sobre los umbrales."));
  Serial.println(F("=================================================="));
}

// ---------------------------------------------------------------- Comandos
void ejecutarComandoRemoto(const String& comando) {
  Serial.printf("[Comando remoto] %s\n", comando.c_str());
  if (comando == "tara") {
    balanza.tare(MUESTRAS_PROMEDIO_HX711);  // El peso actual pasa a ser el nuevo cero.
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

void aplicarDatosDeVision(const String& fruta, float porcentajeManchas, const char* origen) {
  estado.frutaDetectada = fruta;
  estado.porcentajeManchas = porcentajeManchas;
  Serial.printf("[Vision:%s] Fruta=%s Manchas=%.1f %%\n", origen, fruta.c_str(), porcentajeManchas);
}

void procesarLineaSerial(const String& linea) {
  if (linea == "1") { aplicarDatosDeVision("Manzana", estado.porcentajeManchas, "SERIAL"); return; }
  if (linea == "2") { aplicarDatosDeVision("Banano", estado.porcentajeManchas, "SERIAL"); return; }
  if (linea == "3") { aplicarDatosDeVision("Naranja", estado.porcentajeManchas, "SERIAL"); return; }

  if (linea.startsWith("{")) {
    JsonDocument documento;
    if (deserializeJson(documento, linea)) {
      Serial.println(F("[Serial] JSON invalido. Ejemplo: {\"fruta\":\"Banano\",\"manchas\":40.0}"));
      return;
    }
    const String fruta = documento["fruta"] | estado.frutaDetectada.c_str();
    const float manchas = documento["manchas"] | estado.porcentajeManchas;
    aplicarDatosDeVision(fruta, manchas, "SERIAL");
    return;
  }
  Serial.println(F("[Serial] Use 1=Manzana, 2=Banano, 3=Naranja o {\"fruta\":\"Banano\",\"manchas\":40.0}"));
}

// ---------------------------------------------------------------- Wi-Fi
void conectarWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(NOMBRE_RED_WIFI, CLAVE_RED_WIFI, CANAL_WIFI_WOKWI);  // Canal 6 de Wokwi.
  Serial.print(F("Conectando a Wi-Fi"));
  const unsigned long inicio = millis();
  // Única espera bloqueante del programa: ocurre solo una vez en setup().
  while (WiFi.status() != WL_CONNECTED && millis() - inicio < TIEMPO_MAXIMO_CONEXION_WIFI_MS) {
    delay(250);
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

/** Cada 500 ms: peso (promedio de 5 muestras) y gas (ADC de 12 bits). */
void leerSensores() {
  if (!tocaEjecutar(estado.ultimaLecturaSensoresMs, INTERVALO_SENSORES_MS)) {
    return;
  }
  if (balanza.is_ready()) {
    estado.pesoGramos = max(0.0f, balanza.get_units(MUESTRAS_PROMEDIO_HX711));
  }
  estado.gasAdc = analogRead(PIN_MQ135_AO);
  // Voltaje en el pin del ESP32 (después del divisor en el prototipo real).
  estado.voltajeAdc = estado.gasAdc * VOLTAJE_REFERENCIA_ADC / VALOR_MAXIMO_ADC;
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

/** POST con la telemetría; aplica la visión y los comandos. */
void sincronizarConServidor() {
  mantenerWifi();
  if (!estado.servidorConfigurado || WiFi.status() != WL_CONNECTED) {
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
    aplicarDatosDeVision(frutaServidor, manchasServidor, "SERVIDOR");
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
      estado.pesoGramos, estado.gasAdc, estado.porcentajeManchas, estado.frutaDetectada);

  // El pitido suena UNA sola vez, en el instante en que cambia el estado
  // (p. ej. estadoAnterior != SOBREMADURA y estadoActual == SOBREMADURA);
  // mientras el estado se mantiene, el buzzer queda en silencio.
  if (estado.estadoActual != estado.estadoAnterior) {
    emitirPitidoDeEstado(estado.estadoActual);
    Serial.printf("[Estado] %s -> %s\n", nombreEstado(estado.estadoAnterior), nombreEstado(estado.estadoActual));
  }
  // Al retirar la fruta termina el "evento": la próxima podrá alertar.
  if (!hayFrutaSobreBascula) {
    estado.alertaEnviada = false;
  }
  if (estado.estadoActual == EstadoFruta::Sobremadura && !estado.alertaEnviada) {
    estado.alertaPendiente = true;
    estado.alertaEnviada = true;  // Bandera antispam: una sola alerta por evento.
  }
}

/** LED, buzzer y alerta pendiente (Telegram + respaldo serial). */
void controlarActuadores() {
  actualizarLed();
  actualizarBuzzer();
  if (estado.alertaPendiente) {
    estado.alertaPendiente = false;
    mostrarAlertaPorSerial();
    enviarAlertaTelegram();
  }
}

/** Redibuja la OLED con la última lectura (cada 500 ms, junto a los sensores). */
void actualizarPantallaOLED() {
  static unsigned long ultimoDibujoMs = 0;
  if (!tocaEjecutar(ultimoDibujoMs, INTERVALO_SENSORES_MS)) {
    return;
  }
  pantalla.clearDisplay();
  pantalla.setTextSize(1);
  pantalla.setTextColor(SSD1306_WHITE);

  pantalla.setCursor(0, 0);
  pantalla.print(F("NutriVision"));
  pantalla.setCursor(86, 0);
  pantalla.print(WiFi.status() != WL_CONNECTED ? F("SinWiFi") : (estado.ultimaSincronizacionExitosa ? F("Online") : F("WiFi")));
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
    pantalla.printf("Gas:%u Man:%.0f%%", estado.gasAdc, estado.porcentajeManchas);
    pantalla.setCursor(0, 34);
    pantalla.printf("%.0fkcal %.1fg azucar", estado.caloriasEstimadas, estado.azucaresEstimados);
    // Estado en video inverso para que se lea de lejos.
    pantalla.fillRect(0, 48, ANCHO_OLED, 16, SSD1306_WHITE);
    pantalla.setTextColor(SSD1306_BLACK);
    pantalla.setCursor(4, 52);
    pantalla.print(nombreEstado(estado.estadoActual));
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

  conectarWifi();
  clienteTelegram.setCACert(TELEGRAM_CERTIFICATE_ROOT);
  estado.servidorConfigurado = !textoTieneMarcador(URL_SERVIDOR, "TU-APP");
  if (!estado.servidorConfigurado) {
    Serial.println(F("[HTTP] URL_SERVIDOR sin configurar: modo respaldo por monitor serial."));
  }
  Serial.println(F("Listo. Serial: 1=Manzana 2=Banano 3=Naranja o {\"fruta\":\"Banano\",\"manchas\":40}"));
}

void loop() {
  leerComandosSerial();
  leerSensores();
  sincronizarConServidor();
  calcularNutrientesYEstado();
  controlarActuadores();
  actualizarPantallaOLED();
}
