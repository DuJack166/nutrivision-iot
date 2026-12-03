"""
aislador_fruta.py - Separa la fruta del "ruido visual" en fotos reales.

¿Qué problema resuelve?
    Todo el análisis de motor_vision.py (y la red neuronal) se construyó con
    fotos de fruta sobre FONDO BLANCO. Con la cámara web la fruta aparece
    sobre una mesa, una mano, una pared... Ese fondo se confundía con fruta y
    su textura se contaba como "manchas", así que casi todo salía PODRIDA.
    En aprendizaje automático esto se llama CAMBIO DE DOMINIO: el modelo ve
    en la vida real algo distinto de lo que vio al entrenar.

¿Cómo lo resuelve? Convertimos la foto real en una foto "tipo dataset":

    foto real ──> 1. ¿Ya tiene fondo claro? ── sí ──> se usa tal cual
                       │ no
                       ▼
                  2. Detector YOLOX: dibuja una caja alrededor de la fruta
                     (si no encuentra nada, se usa una caja en el centro)
                       ▼
                  3. GrabCut: dentro de esa caja separa píxel a píxel
                     la fruta del fondo (silueta exacta)
                       ▼
                  4. La fruta se pega sobre un fondo BLANCO
                       ▼
                  motor_vision.analizar_imagen()  (el análisis de siempre)

    Así el tipo de fruta y el % de manchas se miden SOLO sobre la fruta: la
    mesa, las sombras y los objetos de alrededor ya no cuentan.

¿Qué es YOLOX?
    Un detector de objetos ("You Only Look Once"): en una sola pasada encuentra
    los objetos de una foto y los encierra en cajas. Viene entrenado con COCO
    (80 clases, entre ellas manzana, banano y naranja). Lo ejecutamos con
    cv2.dnn en formato ONNX, igual que MobileNetV2: sin PyTorch, cabe en Render.
    Modelo: object_detection_yolox_2022nov.onnx del OpenCV Model Zoo
    (licencia Apache 2.0).

¿Qué es GrabCut?
    Un algoritmo clásico de OpenCV. Le damos una caja que "seguro contiene la
    fruta" y él aprende qué colores son fruta y cuáles fondo, y corta por el
    borde exacto. Es la técnica de la "varita mágica" de los editores de fotos.
"""

from pathlib import Path
from threading import Lock

import cv2
import numpy as np

ARCHIVO_DETECTOR = Path(__file__).resolve().parent / "modelos" / "yolox_coco.onnx"

# ---------------------------------------------------------------------------
# Constantes de configuración
# ---------------------------------------------------------------------------

# ¿La foto ya tiene fondo claro? Se miran los píxeles del borde de la foto:
# si la mayoría son claros y sin color, es como las fotos del dataset.
GROSOR_BORDE_FONDO = 0.03          # franja del 3 % del lado en cada borde
SATURACION_MAXIMA_FONDO_CLARO = 40
BRILLO_MINIMO_FONDO_CLARO = 185
FRACCION_MINIMA_BORDE_CLARO = 0.80

# Las fotos de celular pueden medir 4000 px: se reducen antes de todo.
LADO_MAXIMO_FOTO = 1280

# Detector YOLOX: recibe fotos de 640 x 640 px.
LADO_ENTRADA_DETECTOR = 640
COLOR_RELLENO_DETECTOR = 114       # gris con el que YOLOX rellena al ajustar la foto
PASOS_DETECTOR = (8, 16, 32)       # tamaños de la cuadrícula en que YOLOX divide la foto
# Clases de COCO que nos interesan (número de clase -> nombre en español).
CLASES_FRUTA_COCO = {46: "Banano", 47: "Manzana", 49: "Naranja"}
# Desde esta confianza aceptamos la caja del detector. Es baja a propósito:
# una fruta podrida no se parece a las de COCO y el detector duda más,
# pero la caja casi siempre sigue estando bien puesta.
CONFIANZA_MINIMA_CAJA = 0.20

# GrabCut
LADO_MAXIMO_GRABCUT = 480          # se trabaja en pequeño: es más rápido
AMPLIACION_CAJA = 0.08             # se agranda la caja 8 % por si cortó la punta de la fruta
ITERACIONES_GRABCUT = 5
FRACCION_CAJA_CENTRAL = 0.70       # caja de respaldo: el 70 % central de la foto
AREA_MINIMA_FRUTA = 0.01           # la silueta debe ocupar al menos el 1 % de la foto
EROSION_BORDE_SILUETA = 3          # px: quita el halo del fondo pegado al contorno

# Recorte final: margen blanco alrededor de la fruta. Con 12 % la fruta ocupa
# ~50 % del recorte, lo mismo que en las fotos del dataset.
MARGEN_RECORTE = 0.12

_detector = None
_candado_detector = Lock()  # Flask atiende varias peticiones a la vez y la red no es thread-safe


# ---------------------------------------------------------------------------
# 1. ¿La foto ya tiene fondo claro?
# ---------------------------------------------------------------------------

def foto_tiene_fondo_claro(imagen_bgr):
    """True si el borde de la foto es mayoritariamente claro y sin color
    (como el dataset). En ese caso no hace falta aislar nada."""
    alto, ancho = imagen_bgr.shape[:2]
    grosor = max(2, int(min(alto, ancho) * GROSOR_BORDE_FONDO))
    imagen_hsv = cv2.cvtColor(imagen_bgr, cv2.COLOR_BGR2HSV)
    franjas = [imagen_hsv[:grosor], imagen_hsv[-grosor:], imagen_hsv[:, :grosor], imagen_hsv[:, -grosor:]]
    pixeles_borde = np.concatenate([franja.reshape(-1, 3) for franja in franjas])
    es_claro = (pixeles_borde[:, 1] < SATURACION_MAXIMA_FONDO_CLARO) & (pixeles_borde[:, 2] > BRILLO_MINIMO_FONDO_CLARO)
    return float(np.mean(es_claro)) >= FRACCION_MINIMA_BORDE_CLARO


# ---------------------------------------------------------------------------
# 2. Detector YOLOX: ¿dónde está la fruta?
# ---------------------------------------------------------------------------

def _obtener_detector():
    """Carga la red YOLOX una sola vez (la primera vez que se necesita)."""
    global _detector
    if _detector is None:
        _detector = cv2.dnn.readNetFromONNX(str(ARCHIVO_DETECTOR))
    return _detector


def _crear_cuadricula_detector():
    """YOLOX divide la foto en cuadrículas de 8, 16 y 32 px. Cada celda predice
    una caja RELATIVA a su posición; esta tabla guarda la posición y el tamaño
    de cada celda para convertir esas predicciones a píxeles reales."""
    posiciones, tamanos = [], []
    for paso in PASOS_DETECTOR:
        celdas = LADO_ENTRADA_DETECTOR // paso
        columnas, filas = np.meshgrid(np.arange(celdas), np.arange(celdas))
        posiciones.append(np.stack((columnas, filas), axis=2).reshape(-1, 2))
        tamanos.append(np.full((celdas * celdas, 1), paso))
    return np.concatenate(posiciones).astype(np.float32), np.concatenate(tamanos).astype(np.float32)


POSICIONES_CELDAS, TAMANOS_CELDAS = _crear_cuadricula_detector()


def detectar_fruta(imagen_bgr):
    """
    Busca manzanas, bananos o naranjas en la foto.
    Devuelve {"caja": (x0, y0, x1, y1), "fruta", "confianza"} de la fruta más
    segura, o None si no encontró ninguna con confianza suficiente.
    """
    alto, ancho = imagen_bgr.shape[:2]
    # La foto se encoge sin deformarla y se rellena de gris hasta 640 x 640.
    escala = min(LADO_ENTRADA_DETECTOR / alto, LADO_ENTRADA_DETECTOR / ancho)
    alto_escalado, ancho_escalado = int(alto * escala), int(ancho * escala)
    entrada = np.full((LADO_ENTRADA_DETECTOR, LADO_ENTRADA_DETECTOR, 3), COLOR_RELLENO_DETECTOR, np.uint8)
    entrada[:alto_escalado, :ancho_escalado] = cv2.resize(imagen_bgr, (ancho_escalado, alto_escalado))
    lote = entrada.transpose(2, 0, 1)[np.newaxis].astype(np.float32)

    with _candado_detector:
        red = _obtener_detector()
        red.setInput(lote)
        predicciones = red.forward(red.getUnconnectedOutLayersNames())[0][0].copy()

    # Cada fila: centro x, centro y, ancho, alto, "¿hay objeto?", 80 puntajes de clase.
    centros = (predicciones[:, :2] + POSICIONES_CELDAS) * TAMANOS_CELDAS
    tamanos = np.exp(predicciones[:, 2:4]) * TAMANOS_CELDAS
    puntajes = predicciones[:, 4:5] * predicciones[:, 5:]

    mejor = None
    for clase, fruta in CLASES_FRUTA_COCO.items():
        indice = int(np.argmax(puntajes[:, clase]))
        confianza = float(puntajes[indice, clase])
        if confianza >= CONFIANZA_MINIMA_CAJA and (mejor is None or confianza > mejor["confianza"]):
            (centro_x, centro_y), (ancho_caja, alto_caja) = centros[indice] / escala, tamanos[indice] / escala
            caja = (
                int(max(0, centro_x - ancho_caja / 2)), int(max(0, centro_y - alto_caja / 2)),
                int(min(ancho, centro_x + ancho_caja / 2)), int(min(alto, centro_y + alto_caja / 2)),
            )
            mejor = {"caja": caja, "fruta": fruta, "confianza": round(confianza, 4)}
    return mejor


# ---------------------------------------------------------------------------
# 3. GrabCut: silueta exacta de la fruta dentro de la caja
# ---------------------------------------------------------------------------

def caja_central(imagen_bgr):
    """Caja de respaldo cuando el detector no encuentra la fruta: se asume
    que el usuario la puso en el centro de la cámara."""
    alto, ancho = imagen_bgr.shape[:2]
    margen_x, margen_y = int(ancho * (1 - FRACCION_CAJA_CENTRAL) / 2), int(alto * (1 - FRACCION_CAJA_CENTRAL) / 2)
    return margen_x, margen_y, ancho - margen_x, alto - margen_y


def recortar_con_grabcut(imagen_bgr, caja):
    """
    Devuelve la máscara (255 = fruta) del tamaño de la foto original.
    Pasos: GrabCut dentro de la caja -> limpieza morfológica -> se queda con
    la región más grande -> rellena huecos (una mancha negra de podredumbre
    también es fruta) -> erosiona un poco el borde.
    """
    alto, ancho = imagen_bgr.shape[:2]
    escala = min(1.0, LADO_MAXIMO_GRABCUT / max(alto, ancho))
    pequena = cv2.resize(imagen_bgr, (int(ancho * escala), int(alto * escala)), interpolation=cv2.INTER_AREA)
    alto_p, ancho_p = pequena.shape[:2]

    x0, y0, x1, y1 = (valor * escala for valor in caja)
    extra_x, extra_y = (x1 - x0) * AMPLIACION_CAJA, (y1 - y0) * AMPLIACION_CAJA
    x0, y0 = int(max(1, x0 - extra_x)), int(max(1, y0 - extra_y))
    x1, y1 = int(min(ancho_p - 2, x1 + extra_x)), int(min(alto_p - 2, y1 + extra_y))
    if x1 - x0 < 10 or y1 - y0 < 10:
        return None

    mascara = np.zeros((alto_p, ancho_p), np.uint8)
    modelo_fondo, modelo_fruta = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    cv2.grabCut(pequena, mascara, (x0, y0, x1 - x0, y1 - y0), modelo_fondo, modelo_fruta,
                ITERACIONES_GRABCUT, cv2.GC_INIT_WITH_RECT)
    silueta = np.where((mascara == cv2.GC_FGD) | (mascara == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)

    nucleo = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    silueta = cv2.morphologyEx(silueta, cv2.MORPH_OPEN, nucleo)
    silueta = cv2.morphologyEx(silueta, cv2.MORPH_CLOSE, nucleo)
    contornos, _ = cv2.findContours(silueta, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contornos:
        return None
    contorno_mayor = max(contornos, key=cv2.contourArea)
    if cv2.contourArea(contorno_mayor) < AREA_MINIMA_FRUTA * alto_p * ancho_p:
        return None

    silueta = np.zeros_like(silueta)
    cv2.drawContours(silueta, [contorno_mayor], -1, 255, thickness=cv2.FILLED)
    silueta = cv2.erode(silueta, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * EROSION_BORDE_SILUETA + 1,) * 2))
    return cv2.resize(silueta, (ancho, alto), interpolation=cv2.INTER_NEAREST)


# ---------------------------------------------------------------------------
# 4. Pegar la fruta sobre fondo blanco
# ---------------------------------------------------------------------------

def pegar_sobre_blanco(imagen_bgr, silueta):
    """Recorte cuadrado centrado en la fruta, con margen y fondo blanco: queda
    igual que una foto del dataset."""
    filas, columnas = np.nonzero(silueta)
    x0, x1, y0, y1 = columnas.min(), columnas.max(), filas.min(), filas.max()
    lado_fruta = max(x1 - x0, y1 - y0) + 1
    lado = int(lado_fruta * (1 + 2 * MARGEN_RECORTE))
    centro_x, centro_y = (x0 + x1) // 2, (y0 + y1) // 2

    solo_fruta = imagen_bgr.copy()
    solo_fruta[silueta == 0] = 255
    lienzo = np.full((lado, lado, 3), 255, np.uint8)
    inicio_x, inicio_y = centro_x - lado // 2, centro_y - lado // 2
    desde_x, desde_y = max(inicio_x, 0), max(inicio_y, 0)
    hasta_x, hasta_y = min(inicio_x + lado, imagen_bgr.shape[1]), min(inicio_y + lado, imagen_bgr.shape[0])
    lienzo[desde_y - inicio_y:hasta_y - inicio_y, desde_x - inicio_x:hasta_x - inicio_x] = \
        solo_fruta[desde_y:hasta_y, desde_x:hasta_x]
    return lienzo


def dibujar_deteccion(imagen_bgr, caja, silueta, texto):
    """Foto original con la caja del detector (amarillo) y la silueta (verde),
    para mostrar en la web qué parte de la foto se analizó."""
    dibujo = imagen_bgr.copy()
    contornos, _ = cv2.findContours(silueta, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    grosor = max(2, int(max(dibujo.shape[:2]) / 300))
    cv2.drawContours(dibujo, contornos, -1, (80, 220, 80), grosor)
    x0, y0, x1, y1 = caja
    cv2.rectangle(dibujo, (x0, y0), (x1, y1), (0, 210, 255), grosor)
    escala_texto = max(0.5, max(dibujo.shape[:2]) / 900)
    cv2.putText(dibujo, texto, (x0 + 4, max(y0 - 8, 20)), cv2.FONT_HERSHEY_SIMPLEX,
                escala_texto, (0, 210, 255), grosor, cv2.LINE_AA)
    return dibujo


# ---------------------------------------------------------------------------
# 5. Función principal (la llama app.py)
# ---------------------------------------------------------------------------

# [OBJETIVO 2] [CRITERIO 13] Fotos reales: aislar la fruta del fondo antes de analizarla.
def aislar_fruta(imagen_bgr):
    """
    Recibe la foto real (BGR) y devuelve un diccionario:
        imagen_aislada     -> fruta sobre fondo blanco, lista para analizar_imagen().
        metodo             -> "fondo_claro", "detector+grabcut" o "grabcut_central".
        fruta_detector     -> fruta que vio YOLOX (o None).
        confianza_detector -> confianza de YOLOX entre 0 y 1 (o 0).
        imagen_deteccion   -> foto original con la caja y la silueta dibujadas (o None).
    Lanza ValueError si no logra separar ninguna fruta: es mejor decir "no la
    encontré" que inventar un diagnóstico de PODRIDA.
    """
    alto, ancho = imagen_bgr.shape[:2]
    if max(alto, ancho) > LADO_MAXIMO_FOTO:
        escala = LADO_MAXIMO_FOTO / max(alto, ancho)
        imagen_bgr = cv2.resize(imagen_bgr, (int(ancho * escala), int(alto * escala)), interpolation=cv2.INTER_AREA)

    if foto_tiene_fondo_claro(imagen_bgr):
        return {"imagen_aislada": imagen_bgr, "metodo": "fondo_claro",
                "fruta_detector": None, "confianza_detector": 0.0, "imagen_deteccion": None}

    deteccion = detectar_fruta(imagen_bgr)
    if deteccion:
        caja, metodo = deteccion["caja"], "detector+grabcut"
        texto = f"{deteccion['fruta']} {deteccion['confianza'] * 100:.0f}%"
    else:
        caja, metodo, texto = caja_central(imagen_bgr), "grabcut_central", "Fruta (centro)"

    silueta = recortar_con_grabcut(imagen_bgr, caja)
    if silueta is None:
        raise ValueError(
            "No se pudo separar la fruta del fondo. Acerca la fruta a la cámara, "
            "ponla en el centro y con buena luz."
        )

    return {
        "imagen_aislada": pegar_sobre_blanco(imagen_bgr, silueta),
        "metodo": metodo,
        "fruta_detector": deteccion["fruta"] if deteccion else None,
        "confianza_detector": deteccion["confianza"] if deteccion else 0.0,
        "imagen_deteccion": dibujar_deteccion(imagen_bgr, caja, silueta, texto),
    }
