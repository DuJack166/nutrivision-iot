pbpaste > CLAUDE.md

Lee primero CLAUDE.md y los documentos de la carpeta /docs para entender por completo el proyecto NutriVision IoT.

Construye todo el proyecto de forma súper clara, bien organizada, fácil de entender y explicar en una sustentación universitaria, usando nombres de variables, funciones y comentarios en español claro.

Ejecuta en este orden:

1. Revisa la estructura real dentro de `/dataset_crudo/` y crea `preparar_dataset.py` para seleccionar automáticamente exactamente 20 fotos de cada una de las 6 categorías (manzanas frescas, manzanas podridas, bananos frescos, bananos podridos, naranjas frescas y naranjas podridas = 120 fotos en total), redimensionarlas en `static/dataset/` y generar `datos_dataset.json` clasificando las podridas entre MADURA (manchas moderadas) y SOBREMADURA (deterioro alto). Ejecuta el script y verifica que queden las 120 fotos listas. Agrega `dataset_crudo/` a `.gitignore`.

2. Crea `motor_vision.py` (extracción de características HSV/forma + cálculo real de `porcentaje_manchas` + imagen procesada en base64) y `entrenar_modelo.py` para entrenar la red neuronal liviana (`MLPClassifier` de `scikit-learn`) sobre las 3 frutas. Ejecuta `entrenar_modelo.py`, guarda `modelo_frutas.joblib` y `metricas_modelo.json`, y muéstrame la precisión (accuracy) obtenida.

3. Construye `app.py` (Flask) con todos los endpoints en español definidos en CLAUDE.md, gestionando los dos modos de operación:
   - "Modo IoT en Vivo (Wokwi)" conectado en tiempo real con el ESP32 vía `POST /api/esp32/sincronizar`.
   - "Modo Laboratorio Virtual 3D" como respaldo offline donde al colocar una fruta aleatoria se simulan peso y gas coherentes.

4. Crea la interfaz web (`templates/index.html`, `static/js/gemelo3d.js`, `static/js/graficas.js`, `static/js/app.js`, `static/css/estilos.css`) limpia, intuitiva y visualmente sobresaliente:
   - Gemelo Digital 3D en Three.js (báscula con plataforma, HX711, ESP32, pantalla OLED 3D en vivo, LED RGB emisivo, sensor MQ-135 con partículas de gas y la fruta 3D sobre el plato).
   - Botón "Colocar Fruta Aleatoria del Dataset", galería filtrable de las 120 fotos (por fruta y estado) y opción de subir foto o usar cámara web.
   - Panel comparativo claro: foto real del dataset vs. máscara OpenCV de manchas + fruta predicha por la red neuronal vs. etiqueta real del dataset (Acierto / Error) + calorías y azúcares estimados.
   - Gráficas históricas en tiempo real (Peso en g y Gas ADC/Voltaje) y botones de control remoto hacia el ESP32 (Tara remota, Probar Buzzer, Probar LED, Reiniciar Alerta).
   - Pestaña de Sustentación (Entrega 3 y 4) con métricas reales del modelo entrenado, tabla de análisis de error cuantitativo, cumplimiento de objetivos, conclusiones y mejoras futuras.

5. Crea dentro de `/firmware/`:
   - `nutrivision_wokwi.ino` cumpliendo al 100% las reglas de Clean Code en español de CLAUDE.md (conectado a `/api/esp32/sincronizar`, con comandos remotos, alerta real a Telegram y respaldo por monitor serial).
   - `diagram.json`, `libraries.txt` y `diagrama_flujo_final.mmd` (Mermaid actualizado).

6. Crea `requirements.txt`, `Procfile` (listos para Render) y un archivo `GUIA_SUSTENTACION.md` donde me expliques en lenguaje sencillo qué hace cada archivo y cada función para que yo pueda sustentar el código con total seguridad.

7. Al terminar, levanta el servidor Flask en local, prueba todos los endpoints (incluyendo una simulación con `curl` del ESP32 llamando a `/api/esp32/sincronizar`), confirma que todo corra sin errores y dime qué 3 líneas cambiar en `nutrivision_wokwi.ino` cuando lo suba a Render.