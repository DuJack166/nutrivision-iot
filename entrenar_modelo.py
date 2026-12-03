"""
entrenar_modelo.py - Entrena la red neuronal liviana de NutriVision.

Tarea: reconocer QUÉ fruta es (Manzana, Banano o Naranja) a partir de las
características de color y forma que calcula motor_vision.py.
Además mide qué tan bien se acierta el ESTADO (FRESCA / MADURA / PODRIDA)
con las reglas de reglas_estado.py usando la fruta que predijo la red.

Datos:
    ENTRENAMIENTO -> dataset_crudo/dataset/train (hasta 1500 fotos por carpeta,
                     cada una con 1 copia "aumentada": otra luz, otro color de
                     cámara, desenfoque y giro).
    PRUEBA        -> las 105 fotos de static/dataset/ (ver preparar_dataset.py).

¡Cuidado con la fuga de datos de Kaggle!
    Kaggle separó train y test DESPUÉS de crear copias rotadas, volteadas,
    con ruido o desplazadas de cada foto. Resultado: cada foto de test tiene
    su original o alguna copia dentro de train. Si entrenáramos así, la red
    ya habría "visto" la misma fruta y la exactitud saldría inflada.
    Solución: agrupar por "foto base" (el nombre sin el prefijo de aumento)
    y EXCLUIR de train todas las variantes de las 105 fotos de prueba.
    Además se excluyen las fotos de train que son la MISMA fruta con otro
    nombre de archivo (Kaggle repite algunas): se detectan por su huella
    visual (motor_vision.calcular_firma_visual).

¿Por qué MLPClassifier?
    Es un perceptrón multicapa (red neuronal densa) liviano: entrena en
    segundos en un portátil, no necesita GPU y cabe en un archivo pequeño.

Versión 3 (actual): TRANSFER LEARNING. A las características se suman las
1280 que extrae MobileNetV2, una CNN preentrenada en ImageNet (ver
extractor_cnn.py). La v2 confundía manzanas rojas con naranjas (8 errores):
los promedios de color de ambas se parecen; la CNN "ve" la textura porosa de
la naranja y el brillo liso de la manzana.

Versión 2 del entrenamiento (mejoras que se conservan):
    1. 223 características (antes 44): color de la cáscara SANA, forma,
       textura e histograma de bordes (ver motor_vision.py). Antes una naranja
       podrida se confundía con banano porque todo se veía café.
    2. Aumento de datos: cada foto se repite con otra iluminación y otro
       balance de blancos. Así la red no depende de la luz de Kaggle y
       funciona mejor con fotos del celular o la cámara web.
    3. Comité de 5 redes MLP que votan (promedian sus probabilidades). Cada
       red arranca con pesos aleatorios distintos y se equivoca en casos
       distintos; el promedio es más estable que una sola red.
"""

import json
import random
import re
from datetime import datetime
from pathlib import Path

import cv2
import joblib
import numpy as np
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
from sklearn.ensemble import VotingClassifier
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from motor_vision import (
    analizar_imagen, calcular_firma_visual, cargar_imagen_bgr, obtener_nombres_caracteristicas,
    redimensionar_para_analisis, son_fotos_duplicadas,
)
from reglas_estado import ESTADOS, diagnosticar_estado, diagnosticar_estado_solo_vision

CARPETA_PROYECTO = Path(__file__).resolve().parent
CARPETA_TRAIN = CARPETA_PROYECTO / "dataset_crudo" / "dataset" / "train"  # único nivel usado
ARCHIVO_METADATA = CARPETA_PROYECTO / "datos_dataset.json"
ARCHIVO_MODELO = CARPETA_PROYECTO / "modelo_frutas.joblib"
ARCHIVO_METRICAS = CARPETA_PROYECTO / "metricas_modelo.json"

FOTOS_POR_CARPETA = 1500
COPIAS_AUMENTADAS_POR_FOTO = 1
SEMILLA = 42

# Arquitectura del comité de redes neuronales.
CAPAS_OCULTAS = (128, 64)
REDES_EN_COMITE = 5
# alpha = regularización L2: castiga pesos muy grandes para que la red no
# memorice detalles de Kaggle y generalice a fotos nuevas.
REGULARIZACION_ALPHA = 1.0

# Versiones anteriores evaluadas sobre ESTAS MISMAS 105 fotos de prueba
# (se cargaron los modelos guardados de cada versión y se midieron aquí).
COMPARACION_VERSIONES_ANTERIORES = [
    {"version": "v1", "exactitud": 0.9524, "descripcion": "1 MLP, 44 características de color"},
    {"version": "v2", "exactitud": 0.9714, "descripcion": "5 MLP, 223 características de color, forma, textura y bordes"},
]
CLASES = ["Manzana", "Banano", "Naranja"]

# Prefijos que Kaggle agrega a las copias aumentadas de una misma foto.
PATRON_PREFIJO_AUMENTO = re.compile(r"^(rotated_by_\d+_|vertical_flip_|saltandpepper_|translation_)")

CARPETA_A_FRUTA = {
    "freshapples": "Manzana", "rottenapples": "Manzana",
    "freshbanana": "Banano",  "rottenbanana": "Banano",
    "freshoranges": "Naranja", "rottenoranges": "Naranja",
}


def obtener_nombre_base(nombre_archivo):
    """'rotated_by_15_Screen Shot X.png' -> 'Screen Shot X.png' (la foto original)."""
    return PATRON_PREFIJO_AUMENTO.sub("", nombre_archivo)


# [CRITERIO 9] Control de fuga de datos: las fotos de prueba nunca entran al entrenamiento.
def obtener_fotos_base_de_prueba():
    """Conjunto (carpeta, foto base) de las 105 fotos de prueba."""
    metadata = json.loads(ARCHIVO_METADATA.read_text(encoding="utf-8"))
    return {(foto["carpeta_origen"], obtener_nombre_base(foto["archivo_origen"])) for foto in metadata}


def obtener_firmas_de_prueba():
    """Huella visual de cada una de las 105 fotos de prueba."""
    metadata = json.loads(ARCHIVO_METADATA.read_text(encoding="utf-8"))
    return [calcular_firma_visual(CARPETA_PROYECTO / foto["ruta_imagen"]) for foto in metadata]


def agrupar_por_foto_base(archivos):
    """{foto base: [archivos]} -> una foto original con todas sus copias aumentadas."""
    grupos = {}
    for archivo in archivos:
        grupos.setdefault(obtener_nombre_base(archivo.name), []).append(archivo)
    return grupos


def elegir_representante(archivos_del_grupo):
    """La copia más fiel del grupo para comparar huellas: original o volteada
    (las rotadas cambian el recorte y no sirven para comparar)."""
    for prefijo in ("Screen Shot", "vertical_flip_"):
        for archivo in archivos_del_grupo:
            if archivo.name.startswith(prefijo):
                return archivo
    return None


def es_gemela_de_prueba(archivos_del_grupo, firmas_prueba):
    """True si la foto base es la MISMA fruta que alguna foto de prueba."""
    representante = elegir_representante(archivos_del_grupo)
    if representante is None:
        return False
    firma = calcular_firma_visual(representante)
    return any(son_fotos_duplicadas(firma, firma_prueba) for firma_prueba in firmas_prueba)


def crear_copia_aumentada(imagen_bgr, generador_aleatorio):
    """
    Aumento de datos: devuelve una versión "fotografiada distinto" de la fruta.
      - Brillo y contraste aleatorios (otra iluminación).
      - Ganancia distinta por canal B, G, R (otro balance de blancos de cámara).
      - Desenfoque leve la mitad de las veces (cámara web, foto movida).
      - Giro de 0, 90, 180 o 270 grados (la fruta puede estar en cualquier posición).
    """
    copia = imagen_bgr.astype(np.float32)
    copia = copia * generador_aleatorio.uniform(0.75, 1.2) + generador_aleatorio.uniform(-20, 20)
    copia = copia * np.array([generador_aleatorio.uniform(0.9, 1.1) for _ in range(3)])
    copia = np.clip(copia, 0, 255).astype(np.uint8)
    if generador_aleatorio.random() < 0.5:
        copia = cv2.GaussianBlur(copia, (3, 3), 0)
    giros = generador_aleatorio.choice([0, 1, 2, 3])
    return np.rot90(copia, giros).copy()


# [OBJETIVO 2] [CRITERIO 9] Carga TRAIN excluyendo variantes y gemelas de las fotos de prueba.
def cargar_datos_entrenamiento():
    """
    Toma hasta 1500 fotos por carpeta de TRAIN (+ sus copias aumentadas) y
    calcula sus características.
    Antes excluye (1) todas las variantes de las fotos de prueba por nombre
    y (2) las fotos "gemelas" de una foto de prueba aunque tengan otro nombre.
    """
    generador_aleatorio = random.Random(SEMILLA)
    fotos_base_prueba = obtener_fotos_base_de_prueba()
    firmas_prueba = obtener_firmas_de_prueba()
    caracteristicas, etiquetas = [], []
    descartadas_total = 0
    excluidas_por_fuga = 0
    excluidas_por_gemela = 0

    for carpeta, fruta in CARPETA_A_FRUTA.items():
        grupos = agrupar_por_foto_base(sorted((CARPETA_TRAIN / carpeta).glob("*.png")))
        archivos = []
        for foto_base, archivos_del_grupo in grupos.items():
            if (carpeta, foto_base) in fotos_base_prueba:
                excluidas_por_fuga += len(archivos_del_grupo)
            elif es_gemela_de_prueba(archivos_del_grupo, firmas_prueba):
                excluidas_por_gemela += len(archivos_del_grupo)
            else:
                archivos.extend(archivos_del_grupo)
        generador_aleatorio.shuffle(archivos)

        usadas = 0
        for archivo in archivos:
            analisis = analizar_imagen(archivo, incluir_imagen_anotada=False)
            if not analisis["segmentacion_valida"]:
                descartadas_total += 1
                continue
            caracteristicas.append(analisis["caracteristicas"])
            etiquetas.append(fruta)
            usadas += 1
            imagen_original = redimensionar_para_analisis(cargar_imagen_bgr(archivo))
            for _ in range(COPIAS_AUMENTADAS_POR_FOTO):
                copia = crear_copia_aumentada(imagen_original, generador_aleatorio)
                analisis_copia = analizar_imagen(copia, incluir_imagen_anotada=False)
                if analisis_copia["segmentacion_valida"]:
                    caracteristicas.append(analisis_copia["caracteristicas"])
                    etiquetas.append(fruta)
            if usadas == FOTOS_POR_CARPETA:
                break
        print(f"  train/{carpeta:14s}: {usadas} fotos usadas")

    exclusiones = {"por_nombre": excluidas_por_fuga, "por_gemela_visual": excluidas_por_gemela}
    return np.array(caracteristicas), np.array(etiquetas), descartadas_total, exclusiones


def cargar_datos_prueba():
    """Carga las 105 fotos de static/dataset/ con su etiqueta real, su % de
    manchas medido y el gas esperado (para evaluar también el ESTADO)."""
    metadata = json.loads(ARCHIVO_METADATA.read_text(encoding="utf-8"))
    caracteristicas, etiquetas, estados, manchas, mohos, gases = [], [], [], [], [], []
    for foto in metadata:
        analisis = analizar_imagen(CARPETA_PROYECTO / foto["ruta_imagen"], incluir_imagen_anotada=False)
        if not analisis["segmentacion_valida"]:
            raise RuntimeError(f"Foto de prueba sin segmentación válida: {foto['ruta_imagen']}")
        caracteristicas.append(analisis["caracteristicas"])
        etiquetas.append(foto["fruta"])
        estados.append(foto["estado_real"])
        manchas.append(analisis["porcentaje_manchas"])
        mohos.append(analisis["porcentaje_moho"])
        gases.append(foto["gas_esperado_adc"])
    return (np.array(caracteristicas), np.array(etiquetas), np.array(estados),
            np.array(manchas), np.array(mohos), np.array(gases))


def evaluar_estados(frutas_predichas, estados_reales, manchas, mohos, gases):
    """
    Mide el acierto de ESTADO con las mismas reglas del servidor y el firmware,
    usando la fruta que PREDIJO la red (como en la vida real, el sistema no
    conoce la etiqueta).
      - Solo visión: únicamente el % de manchas y de moho (la cámara).
      - Fusión visión + gas: agrega el gas esperado de cada muestra. Ese gas se
        simula a partir de la etiqueta, así que mide la lógica de fusión, no
        una medición química real.
    """
    solo_vision = np.array([
        diagnosticar_estado_solo_vision(m, f, h) for m, f, h in zip(manchas, frutas_predichas, mohos)
    ])
    fusion = np.array([
        diagnosticar_estado(g, m, f, None, h) for g, m, f, h in zip(gases, manchas, frutas_predichas, mohos)
    ])
    exactitud_vision_por_fruta = {}
    for fruta in CLASES:
        filtro = frutas_predichas == fruta
        exactitud_vision_por_fruta[fruta] = round(float(accuracy_score(estados_reales[filtro], solo_vision[filtro])), 4)
    return {
        "exactitud_solo_vision": round(float(accuracy_score(estados_reales, solo_vision)), 4),
        "exactitud_fusion_gas": round(float(accuracy_score(estados_reales, fusion)), 4),
        "exactitud_solo_vision_por_fruta_predicha": exactitud_vision_por_fruta,
        "matriz_solo_vision": {
            "etiquetas": ESTADOS,
            "valores": confusion_matrix(estados_reales, solo_vision, labels=ESTADOS).tolist(),
        },
        "predicciones_solo_vision": solo_vision,
    }


# [OBJETIVO 2] Red neuronal liviana: MLPClassifier con capas ocultas 128 -> 64 -> 3 salidas.
def crear_red_neuronal(semilla):
    """Una red MLP: 1504 entradas (224 propias + 1280 de MobileNetV2) -> 128 -> 64 -> 3 salidas (ReLU).
    early_stopping detiene el entrenamiento cuando deja de mejorar en un 10 %
    de validación interna, para evitar el sobreajuste."""
    return MLPClassifier(
        hidden_layer_sizes=CAPAS_OCULTAS,
        activation="relu",
        alpha=REGULARIZACION_ALPHA,
        early_stopping=True,
        max_iter=500,
        random_state=semilla,
    )


# [OBJETIVO 2] [CRITERIO 11] Escalador + comité de 5 redes MLP que votan.
def crear_modelo():
    """
    Pipeline de dos pasos:
      1. StandardScaler: pone todas las características en la misma escala
         (media 0, desviación 1). Sin esto, la red aprendería peor porque
         unas variables tienen valores mucho más grandes que otras.
      2. Comité (VotingClassifier "soft") de 5 redes MLP: cada una da sus
         probabilidades y el comité las PROMEDIA. Gana la fruta con el mayor
         promedio. Así un error aislado de una red no decide el resultado.
    """
    comite = VotingClassifier(
        [(f"red_{numero}", crear_red_neuronal(SEMILLA + numero)) for numero in range(REDES_EN_COMITE)],
        voting="soft",
    )
    return Pipeline([("escalador", StandardScaler()), ("comite_redes", comite)])


# [OBJETIVO 5] Entrena, evalúa en 105 fotos NO vistas y guarda metricas_modelo.json.
def main():
    print("Extrayendo características de TRAIN...")
    x_entrenamiento, y_entrenamiento, descartadas, exclusiones = cargar_datos_entrenamiento()
    print(f"  Total entrenamiento: {len(y_entrenamiento)} fotos ({descartadas} descartadas)")
    print(f"  Excluidas de train por ser variantes de las fotos de prueba: {exclusiones['por_nombre']}")
    print(f"  Excluidas de train por ser gemelas visuales de una foto de prueba: {exclusiones['por_gemela_visual']}")

    print("\nExtrayendo características de las 105 fotos de prueba...")
    x_prueba, y_prueba, estados_prueba, manchas_prueba, mohos_prueba, gases_prueba = cargar_datos_prueba()

    print("\nEntrenando red neuronal...")
    modelo = crear_modelo()
    modelo.fit(x_entrenamiento, y_entrenamiento)
    redes = modelo.named_steps["comite_redes"].estimators_
    epocas = [int(red.n_iter_) for red in redes]
    validaciones = [round(float(red.best_validation_score_), 4) for red in redes]
    print(f"  Épocas por red: {epocas} | validación interna por red: {validaciones}")

    # ----- Evaluación estricta sobre fotos no vistas: FRUTA -----
    y_predicho = modelo.predict(x_prueba)
    exactitud = accuracy_score(y_prueba, y_predicho)
    reporte = classification_report(y_prueba, y_predicho, labels=CLASES, output_dict=True, zero_division=0)
    matriz = confusion_matrix(y_prueba, y_predicho, labels=CLASES)

    exactitud_por_estado = {}
    for estado in ESTADOS:
        filtro = estados_prueba == estado
        exactitud_por_estado[estado] = round(float(accuracy_score(y_prueba[filtro], y_predicho[filtro])), 4)

    # ----- Evaluación del ESTADO -----
    evaluacion_estado = evaluar_estados(y_predicho, estados_prueba, manchas_prueba, mohos_prueba, gases_prueba)
    estados_vision = evaluacion_estado.pop("predicciones_solo_vision")

    errores = [
        {"fruta_real": real, "fruta_predicha": pred, "estado_real": est}
        for real, pred, est in zip(y_prueba, y_predicho, estados_prueba) if real != pred
    ]
    errores_estado = [
        {"fruta_real": fruta, "estado_real": real, "estado_solo_vision": pred, "porcentaje_manchas": float(m)}
        for fruta, real, pred, m in zip(y_prueba, estados_prueba, estados_vision, manchas_prueba) if real != pred
    ]

    metricas = {
        "fecha_entrenamiento": datetime.now().isoformat(timespec="seconds"),
        "modelo": "MobileNetV2 (ONNX) + comité de 5 MLPClassifier",
        "arquitectura": {
            "entradas": int(x_entrenamiento.shape[1]),
            "capas_ocultas": list(CAPAS_OCULTAS),
            "salidas": len(CLASES),
            "activacion": "relu",
            "epocas": int(round(np.mean(epocas))),
            "epocas_por_red": epocas,
            "redes_en_comite": REDES_EN_COMITE,
            "regularizacion_alpha": REGULARIZACION_ALPHA,
            "aumento_de_datos": f"{COPIAS_AUMENTADAS_POR_FOTO} copia por foto (brillo, balance de blancos, desenfoque, giro)",
        },
        "datos": {
            "ruta_entrenamiento": "dataset_crudo/dataset/train",
            "ruta_prueba": "static/dataset (105 fotos: 15 por cada fruta-estado que existe en Kaggle; manzana y naranja no tienen MADURA visible)",
            "fotos_entrenamiento": int(len(y_entrenamiento)),
            "fotos_prueba": int(len(y_prueba)),
            "fotos_descartadas_entrenamiento": int(descartadas),
            "fotos_train_excluidas_por_fuga": int(exclusiones["por_nombre"]),
            "fotos_train_excluidas_por_gemela_visual": int(exclusiones["por_gemela_visual"]),
            "nota_fuga": "Kaggle separó train/test después del aumento de datos; se excluyeron de train todas las variantes de las 105 fotos de prueba y las fotos visualmente idénticas con otro nombre.",
        },
        "exactitud": round(float(exactitud), 4),
        "comparacion_versiones": COMPARACION_VERSIONES_ANTERIORES + [{
            "version": "v3", "exactitud": round(float(exactitud), 4),
            "descripcion": "MobileNetV2 (transfer learning) + 5 MLP, 1504 características",
        }],
        "por_fruta": {
            fruta: {
                "precision": round(reporte[fruta]["precision"], 4),
                "recall": round(reporte[fruta]["recall"], 4),
                "f1": round(reporte[fruta]["f1-score"], 4),
                "soporte": int(reporte[fruta]["support"]),
            }
            for fruta in CLASES
        },
        "exactitud_por_estado": exactitud_por_estado,
        "matriz_confusion": {"etiquetas": CLASES, "valores": matriz.tolist()},
        "errores": errores,
        "estado": {**evaluacion_estado, "errores": errores_estado},
    }

    joblib.dump(
        {"modelo": modelo, "clases": CLASES, "nombres_caracteristicas": obtener_nombres_caracteristicas()},
        ARCHIVO_MODELO,
    )
    ARCHIVO_METRICAS.write_text(json.dumps(metricas, ensure_ascii=False, indent=2), encoding="utf-8")

    # ----- Reporte en consola -----
    print(f"\nEXACTITUD DE FRUTA (105 fotos no vistas): {exactitud * 100:.2f}%")
    print(classification_report(y_prueba, y_predicho, labels=CLASES, zero_division=0))
    print("Matriz de confusión de fruta (filas = real, columnas = predicho):")
    print("            " + "  ".join(f"{c:>8s}" for c in CLASES))
    for fruta, fila in zip(CLASES, matriz):
        print(f"  {fruta:8s}  " + "  ".join(f"{v:8d}" for v in fila))
    print(f"\nExactitud de fruta por estado: {exactitud_por_estado}")

    print(f"\nEXACTITUD DE ESTADO solo visión (manchas): {evaluacion_estado['exactitud_solo_vision'] * 100:.2f}%")
    print(f"EXACTITUD DE ESTADO visión + gas:          {evaluacion_estado['exactitud_fusion_gas'] * 100:.2f}%")
    print(f"Estado solo visión por fruta: {evaluacion_estado['exactitud_solo_vision_por_fruta_predicha']}")
    print("Matriz de estado solo visión (filas = real, columnas = diagnosticado):")
    print("               " + "  ".join(f"{e:>11s}" for e in ESTADOS))
    for estado, fila in zip(ESTADOS, evaluacion_estado["matriz_solo_vision"]["valores"]):
        print(f"  {estado:11s}  " + "  ".join(f"{v:11d}" for v in fila))
    print(f"\nModelo guardado en: {ARCHIVO_MODELO}")
    print(f"Métricas guardadas en: {ARCHIVO_METRICAS}")


if __name__ == "__main__":
    main()
