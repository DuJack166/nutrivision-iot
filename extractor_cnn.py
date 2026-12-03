"""
extractor_cnn.py - "Ojos" de la red neuronal: MobileNetV2 preentrenada (transfer learning).

¿Qué es MobileNetV2?
    Una red neuronal CONVOLUCIONAL (CNN) diseñada por Google para celulares.
    Fue entrenada con 1,2 millones de fotos de ImageNet (1000 clases: frutas,
    animales, objetos...). En ese entrenamiento aprendió a reconocer bordes,
    texturas, formas y colores en capas cada vez más abstractas.

¿Qué es transfer learning (aprendizaje por transferencia)?
    Reutilizamos lo que MobileNetV2 YA aprendió y le quitamos su última capa
    (la que decide entre las 1000 clases). Lo que queda convierte cada foto en
    un vector de 1280 números que DESCRIBE lo que ve (piel porosa de naranja,
    brillo liso de manzana, silueta alargada de banano...). Encima ponemos
    NUESTRO comité de redes MLP (entrenar_modelo.py), que aprende a decidir
    Manzana / Banano / Naranja a partir de esos 1280 números.

        foto -> [MobileNetV2: los ojos, ya entrenados] -> 1280 números
             -> [MLPClassifier: el cerebro, entrenado por nosotros] -> fruta

¿Por qué no entrenar la CNN completa?
    Necesitaría GPU y decenas de miles de fotos. Con transfer learning solo se
    entrena la parte pequeña (el MLP), en segundos y en cualquier portátil.

¿Por qué el formato ONNX y OpenCV?
    ONNX es un formato estándar de redes neuronales. OpenCV (cv2.dnn) lo
    ejecuta directamente, sin instalar TensorFlow ni PyTorch (que pesan más de
    500 MB y no caben en el plan gratis de Render). La red pesa 14 MB y tarda
    ~4 ms por foto en CPU.

Modelo: mobilenetv2-12.onnx del ONNX Model Zoo (licencia Apache 2.0).
"""

from pathlib import Path
from threading import Lock

import cv2
import numpy as np

ARCHIVO_RED = Path(__file__).resolve().parent / "modelos" / "mobilenetv2.onnx"
LADO_ENTRADA = 224                                         # MobileNetV2 recibe fotos de 224 x 224
MEDIA_IMAGENET = np.array([0.485, 0.456, 0.406], np.float32)   # normalización usada al entrenarla
DESVIACION_IMAGENET = np.array([0.229, 0.224, 0.225], np.float32)
# Nombre del tensor de salida del "GlobalAveragePool": las 1280 características
# justo ANTES de la capa que decide entre las 1000 clases de ImageNet.
TENSOR_CARACTERISTICAS = "464"
TAMANO_EMBEDDING = 1280

_red = None
_candado = Lock()  # Flask atiende varias peticiones a la vez y la red no es thread-safe


def _obtener_red():
    """Carga la red una sola vez (la primera vez que se necesita)."""
    global _red
    if _red is None:
        _red = cv2.dnn.readNetFromONNX(str(ARCHIVO_RED))
    return _red


def preparar_entrada(recorte_bgr):
    """
    Convierte el recorte de la fruta al formato que espera MobileNetV2:
    224 x 224, RGB, valores 0-1, normalizado con la media y desviación de
    ImageNet, en orden (lote, canal, alto, ancho).
    """
    imagen = cv2.resize(recorte_bgr, (LADO_ENTRADA, LADO_ENTRADA), interpolation=cv2.INTER_AREA)
    imagen = cv2.cvtColor(imagen, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    imagen = (imagen - MEDIA_IMAGENET) / DESVIACION_IMAGENET
    return imagen.transpose(2, 0, 1)[np.newaxis].copy()


# [OBJETIVO 2] [CRITERIO 11] Transfer learning: MobileNetV2 extrae 1280 características de la foto.
def extraer_embedding(recorte_bgr):
    """Vector de 1280 números que describe la foto (salida de MobileNetV2 sin su última capa)."""
    entrada = preparar_entrada(recorte_bgr)
    with _candado:
        red = _obtener_red()
        red.setInput(entrada)
        salida = red.forward(TENSOR_CARACTERISTICAS)
    return salida.reshape(-1).astype(np.float32)
