"""
preparar_dataset.py - Selecciona las 105 fotos de demostración de NutriVision.

Galería: 15 fotos por cada combinación fruta-estado que EXISTE en Kaggle
    Manzana: FRESCA, PODRIDA          -> 30
    Banano:  FRESCA, MADURA, PODRIDA  -> 45
    Naranja: FRESCA, PODRIDA          -> 30      Total: 105 fotos.

¿Por qué no hay manzanas ni naranjas MADURAS en la galería?
    Kaggle solo tiene frutas "fresh" y "rotten". Una manzana o naranja madura
    se ve casi igual que una fresca (su madurez la detecta el GAS del MQ-135,
    ver reglas_estado.py); las "rotten" con pocas manchas igual tienen
    pudrición café o moho: no son comestibles. Antes se etiquetaban como
    MADURA y el sistema le decía al usuario que una naranja con moho estaba
    "madura". El banano sí madura a la vista: sus pecas cafés.

¿Cómo se decide el estado de cada foto? Con su % de manchas y de MOHO reales (OpenCV):
    FRESCA  -> carpeta "fresh"  y manchas < 12 %  y  moho < 2 %
    MADURA  -> (solo banano) carpeta "rotten", pecas 15-48 %, moho < 2 % y
               la cáscara sigue AMARILLA en al menos 25 % (no negra).
    PODRIDA -> carpeta "rotten" y (manchas >= 20 % (banano: >= 56 %) o moho >= 10 %):
               moho o descomposición, NO apta para el consumo.
Los rangos dejan un MARGEN respecto a los umbrales del firmware (15 % y 35 %;
banano 52 %, ver reglas_estado.py). Así una foto MADURA nunca queda pegada al
límite y la etiqueta coincide con lo que ve el diagnóstico.
Antes se dividían las podridas "a ciegas" por la mediana: un banano con 51 %
de manchas quedaba como MADURA y una manzana con 11 % también.

¿De dónde salen las fotos? (en este orden de preferencia)
    1. test, fotos originales ("Screen Shot ...").
    2. test, copias volteadas verticalmente (misma foto sin bordes negros).
    3. train, originales y volteadas: SOLO si test no alcanza. Pasa con las
       naranjas PODRIDA (test solo tiene 7 limpias). entrenar_modelo.py
       excluye del entrenamiento esas fotos y TODAS sus variantes, así la red
       se sigue evaluando sobre fotos que nunca vio.
    Nunca se usan copias rotadas o desplazadas (dejan esquinas negras) ni
    las de ruido "sal y pimienta". Tampoco fotos con fondo de color o madera:
    solo fondo claro, como en la báscula del prototipo. Y nunca la misma
    fruta dos veces: Kaggle repite algunas fotos con otro nombre, así que se
    comparan por su "huella visual" (ver motor_vision.calcular_firma_visual).

¿Por qué ignoramos dataset_crudo/dataset/dataset/?
    Al descomprimir el ZIP de Kaggle quedó una copia idéntica duplicada.

Resultado:
    static/dataset/*.png   -> 105 fotos redimensionadas (máx. 400 px).
    datos_dataset.json     -> metadata de cada foto (fruta, estado, peso, gas...).
"""

import json
import random
import re
import shutil
from pathlib import Path

import cv2
import numpy as np

from motor_vision import (
    analizar_imagen, calcular_firma_visual, cargar_imagen_bgr,
    redimensionar_para_analisis, segmentar_fruta, son_fotos_duplicadas,
)

# ---------------------------------------------------------------------------
# Rutas y configuración
# ---------------------------------------------------------------------------
CARPETA_PROYECTO = Path(__file__).resolve().parent
CARPETA_KAGGLE = CARPETA_PROYECTO / "dataset_crudo" / "dataset"
CARPETA_SALIDA = CARPETA_PROYECTO / "static" / "dataset"
ARCHIVO_METADATA = CARPETA_PROYECTO / "datos_dataset.json"

FOTOS_POR_FRUTA_Y_ESTADO = 15
FRUTAS = ["Manzana", "Banano", "Naranja"]
ESTADOS = ["FRESCA", "MADURA", "PODRIDA"]
ESTADOS_POR_FRUTA = {
    "Manzana": ["FRESCA", "PODRIDA"],
    "Banano": ["FRESCA", "MADURA", "PODRIDA"],
    "Naranja": ["FRESCA", "PODRIDA"],
}
TOTAL_ESPERADO = FOTOS_POR_FRUTA_Y_ESTADO * sum(len(e) for e in ESTADOS_POR_FRUTA.values())  # 105
SEMILLA = 42  # semilla fija: cada ejecución selecciona exactamente las mismas fotos

# Carpetas de Kaggle de cada fruta.
CARPETA_FRESCA = {"Manzana": "freshapples", "Banano": "freshbanana", "Naranja": "freshoranges"}
CARPETA_PODRIDA = {"Manzana": "rottenapples", "Banano": "rottenbanana", "Naranja": "rottenoranges"}

# Rango de % de manchas aceptado para cada estado: (mínimo, máximo) inclusivo.
RANGO_MANCHAS = {
    "FRESCA":      {"Manzana": (0, 11.99), "Banano": (0, 11.99), "Naranja": (0, 11.99)},
    "MADURA":      {"Banano": (15, 48)},
    "PODRIDA":     {"Manzana": (20, 100),  "Banano": (56, 100),  "Naranja": (20, 100)},
}
# Banano MADURO: al menos 25 % de la cáscara todavía amarilla (pecas sobre
# amarillo). Un banano negro o gris por completo ya está podrido.
AMARILLO_MINIMO_BANANO_MADURO = 25.0
# Moho: las frescas y maduras no pueden tener moho (margen bajo el umbral
# de 8 % de reglas_estado.py); con 10 % o más de moho la foto es PODRIDA
# aunque sus manchas estén por debajo de 38 %.
MOHO_MAXIMO_SIN_MOHO = 2.0
MOHO_MINIMO_PODRIDA = 10.0

# Calidad del fondo: al menos el 90 % del borde de la foto debe ser claro y
# sin color (como el plato blanco de la báscula).
FRACCION_MINIMA_BORDE_CLARO = 0.90
BRILLO_MINIMO_FONDO = 190
SATURACION_MAXIMA_FONDO = 40

PREFIJO_VOLTEO = "vertical_flip_"
PATRON_PREFIJO_AUMENTO = re.compile(r"^(rotated_by_\d+_|vertical_flip_|saltandpepper_|translation_)")

# Peso típico de una unidad de cada fruta (gramos) para simular la báscula.
RANGO_PESO_G = {
    "Manzana": (140, 200),
    "Banano":  (110, 150),
    "Naranja": (150, 210),
}

# Lectura ADC esperada del MQ-135 coherente con los umbrales del firmware:
#   FRESCA < 1500  |  MADURA < 2500  |  PODRIDA >= 2500
RANGO_GAS_ADC = {
    "FRESCA":      (600, 1400),
    "MADURA":      (1600, 2400),
    "PODRIDA":     (2600, 3600),
}


def obtener_nombre_base(nombre_archivo):
    """'vertical_flip_Screen Shot X.png' -> 'Screen Shot X.png' (la foto original)."""
    return PATRON_PREFIJO_AUMENTO.sub("", nombre_archivo)


def es_foto_limpia(archivo):
    """Original o volteada verticalmente: sin esquinas negras ni ruido artificial."""
    return archivo.name.startswith("Screen Shot") or archivo.name.startswith(PREFIJO_VOLTEO)


def tiene_fondo_claro(archivo):
    """True si casi todo el borde de la foto es claro y sin color.

    Descarta fotos con fondo de madera, tela o pared de color: ahí la
    segmentación confunde fondo con fruta y el % de manchas no es confiable.
    """
    imagen_hsv = cv2.cvtColor(redimensionar_para_analisis(cargar_imagen_bgr(archivo)), cv2.COLOR_BGR2HSV)
    borde = np.concatenate([imagen_hsv[0], imagen_hsv[-1], imagen_hsv[:, 0], imagen_hsv[:, -1]])
    es_claro = (borde[:, 1] < SATURACION_MAXIMA_FONDO) & (borde[:, 2] > BRILLO_MINIMO_FONDO)
    return float(np.mean(es_claro)) >= FRACCION_MINIMA_BORDE_CLARO


def listar_candidatas(carpeta, generador_aleatorio):
    """
    Devuelve las fotos candidatas de una carpeta en orden de preferencia:
    test originales -> test volteadas -> train originales -> train volteadas.
    Dentro de cada grupo el orden es aleatorio (con semilla fija).
    """
    grupos = []
    for division in ("test", "train"):
        archivos = sorted((CARPETA_KAGGLE / division / carpeta).glob("*.png"))
        originales = [a for a in archivos if a.name.startswith("Screen Shot")]
        volteadas = [a for a in archivos if a.name.startswith(PREFIJO_VOLTEO)]
        for grupo in (originales, volteadas):
            generador_aleatorio.shuffle(grupo)
            grupos.extend((division, archivo) for archivo in grupo)
    return grupos


def calcular_porcentaje_amarillo(archivo):
    """% de la fruta que es amarillo vivo (matiz 18-35, saturación y brillo altos)."""
    imagen_bgr = redimensionar_para_analisis(cargar_imagen_bgr(archivo))
    mascara_fruta, _, imagen_hsv, _ = segmentar_fruta(imagen_bgr)
    matiz, saturacion, brillo = cv2.split(imagen_hsv)
    amarillo = (matiz >= 18) & (matiz <= 35) & (saturacion > 80) & (brillo > 120) & (mascara_fruta > 0)
    return 100.0 * np.count_nonzero(amarillo) / max(np.count_nonzero(mascara_fruta), 1)


def cumple_criterio(estado, manchas, moho, manchas_minimas, manchas_maximas, archivo):
    """¿La foto encaja en el estado? (ver criterios al inicio del archivo)."""
    if estado == "PODRIDA":
        return manchas >= manchas_minimas or moho >= MOHO_MINIMO_PODRIDA
    if not (manchas_minimas <= manchas <= manchas_maximas and moho < MOHO_MAXIMO_SIN_MOHO):
        return False
    if estado == "MADURA":
        return calcular_porcentaje_amarillo(archivo) >= AMARILLO_MINIMO_BANANO_MADURO
    return True


def seleccionar_fotos(fruta, estado, generador_aleatorio, fotos_base_usadas, firmas_usadas, cache_analisis):
    """
    Recorre las candidatas y se queda con las primeras 15 que:
      - tienen segmentación válida y fondo claro,
      - tienen su % de manchas dentro del rango del estado,
      - no son otra versión (original/volteada) de una foto ya elegida,
      - no son visualmente la misma fruta que otra foto ya elegida.
    """
    carpeta = CARPETA_FRESCA[fruta] if estado == "FRESCA" else CARPETA_PODRIDA[fruta]
    manchas_minimas, manchas_maximas = RANGO_MANCHAS[estado][fruta]
    seleccionadas = []

    for division, archivo in listar_candidatas(carpeta, generador_aleatorio):
        clave_base = (carpeta, obtener_nombre_base(archivo.name))
        if clave_base in fotos_base_usadas:
            continue

        if archivo not in cache_analisis:
            analisis = analizar_imagen(archivo, incluir_imagen_anotada=False)
            valida = analisis["segmentacion_valida"] and tiene_fondo_claro(archivo)
            cache_analisis[archivo] = (analisis["porcentaje_manchas"], analisis["porcentaje_moho"]) if valida else None
        if cache_analisis[archivo] is None:
            continue
        manchas, moho = cache_analisis[archivo]
        if not cumple_criterio(estado, manchas, moho, manchas_minimas, manchas_maximas, archivo):
            continue

        firma = calcular_firma_visual(archivo)
        if any(son_fotos_duplicadas(firma, firma_usada) for firma_usada in firmas_usadas):
            continue

        fotos_base_usadas.add(clave_base)
        firmas_usadas.append(firma)
        seleccionadas.append({"carpeta": carpeta, "division": division, "archivo": archivo,
                              "manchas": manchas, "moho": moho})
        if len(seleccionadas) == FOTOS_POR_FRUTA_Y_ESTADO:
            return seleccionadas

    raise RuntimeError(
        f"Solo hay {len(seleccionadas)} fotos de {fruta} {estado} con manchas entre "
        f"{manchas_minimas} % y {manchas_maximas} %."
    )


def guardar_foto_redimensionada(archivo_origen, archivo_destino):
    """Guarda la foto en PNG RGB (fondo blanco) con lado máximo de 400 px."""
    imagen = redimensionar_para_analisis(cargar_imagen_bgr(archivo_origen), lado_maximo=400)
    cv2.imwrite(str(archivo_destino), imagen)


# [OBJETIVO 2] [OBJETIVO 5] Selecciona y etiqueta las 105 fotos de prueba de la galería.
def main():
    generador_aleatorio = random.Random(SEMILLA)

    # Limpiamos la salida para que el script se pueda ejecutar varias veces
    # sin dejar fotos viejas.
    if CARPETA_SALIDA.exists():
        shutil.rmtree(CARPETA_SALIDA)
    CARPETA_SALIDA.mkdir(parents=True)

    metadata = []
    fotos_base_usadas = set()
    firmas_usadas = []
    cache_analisis = {}

    for fruta in FRUTAS:
        for estado in ESTADOS_POR_FRUTA[fruta]:
            fotos = seleccionar_fotos(
                fruta, estado, generador_aleatorio, fotos_base_usadas, firmas_usadas, cache_analisis
            )
            for numero, foto in enumerate(fotos, start=1):
                nombre_salida = f"{fruta.lower()}_{estado.lower()}_{numero:02d}.png"
                guardar_foto_redimensionada(foto["archivo"], CARPETA_SALIDA / nombre_salida)
                metadata.append({
                    "id": len(metadata) + 1,
                    "fruta": fruta,
                    "estado_real": estado,
                    "carpeta_origen": foto["carpeta"],
                    "division_origen": foto["division"],
                    "archivo_origen": foto["archivo"].name,
                    "ruta_imagen": f"static/dataset/{nombre_salida}",
                    "porcentaje_manchas": foto["manchas"],
                    "porcentaje_moho": foto["moho"],
                    "peso_patron_g": round(generador_aleatorio.uniform(*RANGO_PESO_G[fruta]), 1),
                    "gas_esperado_adc": generador_aleatorio.randint(*RANGO_GAS_ADC[estado]),
                })

    ARCHIVO_METADATA.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")

    # Verificación final
    total_fotos = len(list(CARPETA_SALIDA.glob("*.png")))
    assert total_fotos == TOTAL_ESPERADO and len(metadata) == TOTAL_ESPERADO, \
        f"Deben quedar exactamente {TOTAL_ESPERADO} fotos"

    print("Resumen por fruta y estado:")
    for fruta in FRUTAS:
        for estado in ESTADOS_POR_FRUTA[fruta]:
            grupo = [m for m in metadata if m["fruta"] == fruta and m["estado_real"] == estado]
            manchas = [m["porcentaje_manchas"] for m in grupo]
            con_moho = sum(m["porcentaje_moho"] >= MOHO_MINIMO_PODRIDA for m in grupo)
            desde_train = sum(m["division_origen"] == "train" for m in grupo)
            volteadas = sum(m["archivo_origen"].startswith(PREFIJO_VOLTEO) for m in grupo)
            print(f"  {fruta:8s} {estado:12s}: {len(grupo):2d} fotos | manchas {min(manchas):5.1f}% a "
                  f"{max(manchas):5.1f}% | con moho: {con_moho:2d} | volteadas: {volteadas:2d} | de train: {desde_train:2d}")
    print(f"\nTotal: {total_fotos} fotos en {CARPETA_SALIDA}")
    print(f"Metadata: {ARCHIVO_METADATA}")


if __name__ == "__main__":
    main()
