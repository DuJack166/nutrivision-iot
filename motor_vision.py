"""
motor_vision.py - Motor de visión artificial de NutriVision IoT.

¿Qué hace este archivo?
    Recibe una foto de una fruta sobre fondo claro y devuelve:
      1. La máscara de la fruta (qué píxeles son fruta y cuáles son fondo).
      2. El porcentaje real de manchas (zonas marrones u oscuras de deterioro).
      3. Un vector de características numéricas e interpretables para la red neuronal.
      4. Una imagen anotada en base64 (contorno verde + manchas en rojo) para la web.

¿Por qué usamos el espacio de color HSV y no RGB?
    En HSV el color se separa en:
      H (Matiz)       -> "qué color es" (rojo, amarillo, naranja...).
      S (Saturación)  -> "qué tan intenso es el color".
      V (Brillo)      -> "qué tan claro u oscuro es".
    Así es fácil decir "el fondo blanco tiene poca saturación y mucho brillo"
    o "una mancha es oscura (V bajo) o marrón (H anaranjado con V medio)".
    En RGB esas reglas serían mucho más difíciles de escribir y explicar.

Nota: en OpenCV el matiz H va de 0 a 179 (no de 0 a 360) y S y V de 0 a 255.
"""

import base64

import cv2
import numpy as np

from extractor_cnn import TAMANO_EMBEDDING, extraer_embedding

# ---------------------------------------------------------------------------
# Constantes de configuración (con nombre para poder explicarlas y ajustarlas)
# ---------------------------------------------------------------------------

# Segmentación: un píxel es "fruta" si cumple al menos una de estas reglas:
#   - Tiene color (saturación alta).
#   - Es más oscuro que el fondo (el brillo del fondo se mide en los bordes).
#   - Tiene textura (rugosidad): el fondo es liso, la cáscara y el moho no.
SATURACION_MINIMA_FRUTA = 40
# 60 y no menos: las sombras suaves que deja la fruta sobre el fondo son
# apenas un poco más oscuras que él y no deben contarse como fruta.
DIFERENCIA_BRILLO_CON_FONDO = 60
DESVIACION_MINIMA_TEXTURA = 10
TAMANO_VENTANA_TEXTURA = 7

# Un contorno se considera fruta solo si ocupa al menos este % de la imagen.
# Así ignoramos pequeñas sombras, ruido o bordes de la captura de pantalla.
AREA_MINIMA_CONTORNO = 0.02

# Detección de manchas (deterioro) dentro de la fruta:
#   - Píxel oscuro: brillo muy bajo, típico de zonas podridas o moho oscuro.
#   - Píxel marrón: matiz anaranjado-amarillo con saturación y brillo medio
#     (el marrón es un naranja "apagado").
BRILLO_MAXIMO_MANCHA_OSCURA = 90
# Una zona oscura solo cuenta como mancha si NO es un color intenso: la sombra
# de una manzana roja oscura es oscura pero muy saturada (es color sano).
SATURACION_MAXIMA_MANCHA_OSCURA = 150
# Por debajo de este brillo es casi negro: siempre es podredumbre.
BRILLO_NEGRO_ABSOLUTO = 45
MATIZ_MINIMO_MARRON = 5
MATIZ_MAXIMO_MARRON = 22  # más allá es amarillo/verde-oliva (cáscara sana)
SATURACION_MINIMA_MARRON = 50
BRILLO_MAXIMO_MARRON = 170
#   - Moho: zonas gris, blanco sucio o verde-azuladas DENTRO de la fruta
#     (típicas de naranjas podridas). Ninguna cáscara sana es gris: la
#     manzana, el banano y la naranja tienen color (saturación alta).
#     ¿Cómo no confundirlo con un reflejo de luz? El reflejo es casi blanco
#     (brillo > 225); el moho es gris (brillo medio). Antes se exigía además
#     "rugosidad", pero el moho fino de las naranjas es suave y no se contaba:
#     una naranja con 66 % de moho salía con 23 % de manchas.
SATURACION_MAXIMA_MOHO = 50
BRILLO_MINIMO_MOHO = 70
BRILLO_MAXIMO_MOHO = 225          # más brillante = reflejo de luz o fondo
MATIZ_MINIMO_MOHO_VERDE = 75      # moho verde-azulado (Penicillium)
MATIZ_MAXIMO_MOHO_VERDE = 110
SATURACION_MAXIMA_MOHO_VERDE = 120
EROSION_BORDE_MOHO = 7            # px: el borde mezcla fruta y fondo blanco y se ve gris
LAB_A_MAXIMO_MOHO = 2             # el moho es neutro; las pecas cafés tiran a rojo
AREA_MINIMA_ZONA_MOHO = 0.004     # 0,4 % de la fruta
PROFUNDIDAD_MINIMA_MOHO_PX = 18   # la sombra es una franja delgada en el borde
FRACCION_ZONA_SOMBRA = 0.75       # zonas centradas en el 25 % inferior = sombra
# Segmentación: dentro de la envolvente convexa de la fruta, lo gris que NO
# es blanco de fondo también es fruta (moho que el umbral de color no vio).
SATURACION_MAXIMA_RELLENO_GRIS = 60
BRILLO_MAXIMO_RELLENO_GRIS = 230
#   - Pudrición profunda (hueco negro): un "núcleo" muy oscuro EN EL INTERIOR
#     de la fruta y el halo marrón oscuro que lo rodea. Se mide RELATIVO al
#     brillo típico de la propia fruta (su mediana), así funciona igual con
#     buena o mala iluminación.
BRILLO_MAXIMO_NUCLEO_NEGRO = 50       # núcleo: casi negro en valor absoluto...
FACTOR_BRILLO_NUCLEO_PODRIDO = 0.35   # ...o más oscuro que el 35 % del brillo típico
FACTOR_BRILLO_HALO_PODRIDO = 0.80     # halo: más oscuro que el 80 % del brillo típico
EROSION_BORDE_FRUTA = 15              # px: ignora el borde (sombras del contorno y tallo)
AREA_MINIMA_NUCLEO_PODRIDO = 0.005    # el núcleo debe ocupar >= 0,5 % de la fruta

# Muchas fotos de Kaggle están rotadas y tienen esquinas de relleno NEGRO puro.
# Las zonas casi negras que tocan el borde de la imagen son fondo, no fruta.
BRILLO_MAXIMO_RELLENO_NEGRO = 20

# Número de "cajones" (bins) de cada histograma de color.
BINS_MATIZ = 18
BINS_SATURACION = 8
BINS_BRILLO = 8

# Histograma de bordes (HOG simplificado): la fruta recortada se lleva a
# 64x64 px y se divide en 4x4 celdas de 16 px; en cada celda se cuenta en qué
# dirección van los bordes (9 direcciones de 20°). 4 x 4 x 9 = 144 números.
LADO_RECORTE_BORDES = 64
CELDAS_POR_LADO_BORDES = 4
DIRECCIONES_BORDES = 9

# Erosión para medir la textura lejos del contorno (el borde siempre es "rugoso").
EROSION_TEXTURA = 9

# Tamaño de trabajo: reducimos la imagen para que el análisis sea rápido
# y para que todas las fotos se procesen a una escala parecida.
LADO_MAXIMO_ANALISIS = 400


# ---------------------------------------------------------------------------
# 1. Carga de la imagen
# ---------------------------------------------------------------------------

def cargar_imagen_bgr(origen):
    """
    Carga una imagen desde una ruta (str) o desde bytes (foto subida por la web)
    y la devuelve en formato BGR (el formato nativo de OpenCV).

    Si la imagen trae canal de transparencia (alfa), la "pegamos" sobre un
    fondo blanco. Lo hacemos porque las fotos del dataset son PNG con alfa y,
    sin este paso, las zonas transparentes podrían verse negras y confundirse
    con manchas.
    """
    if isinstance(origen, np.ndarray):
        # Imagen ya cargada en memoria (p. ej. una copia aumentada al entrenar).
        imagen = origen.copy()
    elif isinstance(origen, (bytes, bytearray)):
        arreglo_bytes = np.frombuffer(origen, dtype=np.uint8)
        imagen = cv2.imdecode(arreglo_bytes, cv2.IMREAD_UNCHANGED)
    else:
        imagen = cv2.imread(str(origen), cv2.IMREAD_UNCHANGED)

    if imagen is None:
        raise ValueError("No se pudo leer la imagen (archivo dañado o formato no soportado).")

    if imagen.ndim == 2:  # imagen en escala de grises
        imagen = cv2.cvtColor(imagen, cv2.COLOR_GRAY2BGR)
    elif imagen.shape[2] == 4:  # imagen con canal alfa
        color = imagen[:, :, :3].astype(np.float32)
        alfa = imagen[:, :, 3:4].astype(np.float32) / 255.0
        fondo_blanco = np.full_like(color, 255.0)
        imagen = (color * alfa + fondo_blanco * (1.0 - alfa)).astype(np.uint8)

    return imagen


def redimensionar_para_analisis(imagen, lado_maximo=LADO_MAXIMO_ANALISIS):
    """Reduce la imagen (sin deformarla) si su lado mayor supera `lado_maximo`."""
    alto, ancho = imagen.shape[:2]
    escala = lado_maximo / max(alto, ancho)
    if escala >= 1.0:
        return imagen
    nuevo_tamano = (int(ancho * escala), int(alto * escala))
    return cv2.resize(imagen, nuevo_tamano, interpolation=cv2.INTER_AREA)


# ---------------------------------------------------------------------------
# 2. Segmentación: separar la fruta del fondo
# ---------------------------------------------------------------------------

def eliminar_relleno_negro(mascara, brillo):
    """
    Quita de la máscara las regiones casi negras conectadas al borde.

    ¿Por qué? Al rotar la foto (aumento de datos de Kaggle) quedan triángulos
    negros en las esquinas. Son oscuros, así que la regla "oscuro = fruta" los
    tomaría como fruta y además como manchas. Una mancha real está DENTRO de
    la fruta y no toca el borde de la imagen.
    """
    casi_negro = np.where(brillo <= BRILLO_MAXIMO_RELLENO_NEGRO, 255, 0).astype(np.uint8)
    cantidad, etiquetas = cv2.connectedComponents(casi_negro)
    etiquetas_borde = set(np.unique(np.concatenate([
        etiquetas[0, :], etiquetas[-1, :], etiquetas[:, 0], etiquetas[:, -1],
    ]))) - {0}
    for etiqueta in etiquetas_borde:
        mascara[etiquetas == etiqueta] = 0
    return mascara


def estimar_brillo_fondo(saturacion, brillo):
    """Mide el brillo típico del fondo usando los píxeles del borde de la foto
    que no tienen color. Así funciona con fondo blanco puro o gris claro."""
    borde_saturacion = np.concatenate([saturacion[0], saturacion[-1], saturacion[:, 0], saturacion[:, -1]])
    borde_brillo = np.concatenate([brillo[0], brillo[-1], brillo[:, 0], brillo[:, -1]])
    pixeles_fondo = borde_brillo[(borde_saturacion < SATURACION_MINIMA_FRUTA) & (borde_brillo > BRILLO_MAXIMO_RELLENO_NEGRO)]
    return float(np.median(pixeles_fondo)) if pixeles_fondo.size else 255.0


def calcular_mapa_textura(imagen_bgr):
    """Desviación estándar local del gris: alta donde hay rugosidad."""
    gris = cv2.cvtColor(imagen_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    ventana = (TAMANO_VENTANA_TEXTURA, TAMANO_VENTANA_TEXTURA)
    media = cv2.blur(gris, ventana)
    media_cuadrados = cv2.blur(gris * gris, ventana)
    return np.sqrt(np.maximum(media_cuadrados - media * media, 0))


# [OBJETIVO 2] Paso 1 de la visión: separar la fruta del fondo (HSV + morfología).
def segmentar_fruta(imagen_bgr):
    """
    Devuelve (mascara_fruta, contornos_fruta, imagen_hsv, mapa_textura).

    Pasos y su porqué:
      1. Convertimos a HSV para razonar con "color" y "brillo" por separado.
      2. Marcamos como fruta lo que tenga color, sea más oscuro que el fondo
         o tenga textura. Lo de la textura sirve para el moho blanco: tiene el
         mismo color que el fondo, pero es rugoso.
      3. Apertura morfológica: borra puntitos sueltos de ruido.
      4. Cierre morfológico: tapa pequeños huecos dentro de la fruta.
      5. Nos quedamos con los contornos grandes y los rellenamos. Así la
         máscara incluye también brillos blancos de la cáscara (reflejos),
         que de otro modo quedarían como agujeros.
    """
    imagen_hsv = cv2.cvtColor(imagen_bgr, cv2.COLOR_BGR2HSV)
    _, saturacion, brillo = cv2.split(imagen_hsv)

    brillo_fondo = estimar_brillo_fondo(saturacion, brillo)
    tiene_color = saturacion > SATURACION_MINIMA_FRUTA
    es_oscuro = brillo < brillo_fondo - DIFERENCIA_BRILLO_CON_FONDO
    mapa_textura = calcular_mapa_textura(imagen_bgr)
    tiene_textura = mapa_textura > DESVIACION_MINIMA_TEXTURA
    mascara_inicial = np.where(tiene_color | es_oscuro | tiene_textura, 255, 0).astype(np.uint8)
    mascara_inicial = eliminar_relleno_negro(mascara_inicial, brillo)

    nucleo = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mascara_limpia = cv2.morphologyEx(mascara_inicial, cv2.MORPH_OPEN, nucleo, iterations=2)
    mascara_limpia = cv2.morphologyEx(mascara_limpia, cv2.MORPH_CLOSE, nucleo, iterations=3)

    contornos, _ = cv2.findContours(mascara_limpia, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    area_imagen = imagen_bgr.shape[0] * imagen_bgr.shape[1]
    contornos_fruta = [c for c in contornos if cv2.contourArea(c) >= AREA_MINIMA_CONTORNO * area_imagen]

    mascara_fruta = np.zeros_like(mascara_limpia)
    cv2.drawContours(mascara_fruta, contornos_fruta, -1, 255, thickness=cv2.FILLED)

    if contornos_fruta:
        mascara_fruta, contornos_fruta = recuperar_zonas_grises(
            mascara_fruta, contornos_fruta, saturacion, brillo, nucleo, area_imagen,
        )
    return mascara_fruta, contornos_fruta, imagen_hsv, mapa_textura


def recuperar_zonas_grises(mascara_fruta, contornos_fruta, saturacion, brillo, nucleo, area_imagen):
    """
    Paso 6 de la segmentación: el moho gris-blanco tiene casi el mismo color
    que el fondo, así que el umbral lo deja FUERA y la fruta queda "mordida"
    (en una naranja se perdía el 21 % justo donde estaba el moho).
    Solución: dentro de la envolvente convexa de la fruta (la "liga" que la
    rodea), los píxeles grises que NO son blanco puro también son fruta.
    El fondo blanco (brillo ~250) no entra porque supera el límite de 230.
    """
    envolvente = np.zeros_like(mascara_fruta)
    contorno_principal = max(contornos_fruta, key=cv2.contourArea)
    cv2.drawContours(envolvente, [cv2.convexHull(contorno_principal)], -1, 255, thickness=cv2.FILLED)
    es_gris = (saturacion < SATURACION_MAXIMA_RELLENO_GRIS) & (brillo < BRILLO_MAXIMO_RELLENO_GRIS)
    agregado = np.where((envolvente > 0) & es_gris, 255, 0).astype(np.uint8)
    mascara = cv2.morphologyEx(cv2.bitwise_or(mascara_fruta, agregado), cv2.MORPH_CLOSE, nucleo, iterations=2)

    contornos, _ = cv2.findContours(mascara, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contornos = [c for c in contornos if cv2.contourArea(c) >= AREA_MINIMA_CONTORNO * area_imagen]
    mascara_final = np.zeros_like(mascara)
    cv2.drawContours(mascara_final, contornos, -1, 255, thickness=cv2.FILLED)
    return mascara_final, contornos


# ---------------------------------------------------------------------------
# 3. Porcentaje de manchas
# ---------------------------------------------------------------------------

def detectar_pudricion_profunda(brillo, mascara_fruta):
    """
    Detecta huecos negros de pudrición y su halo oscuro (típico en manzanas).

    ¿Por qué hace falta? Las reglas de color fijo (marrón / oscuro) a veces no
    marcan un hueco podrido en una manzana roja: el halo es rojo-marrón muy
    saturado y la regla lo confunde con color sano. Entonces una manzana con un
    hueco negro grande salía con 5 % de manchas.

    Pasos:
      1. Interior de la fruta: erosionamos la máscara para ignorar el borde,
         donde están la sombra natural del contorno y el tallo.
      2. Núcleo: píxeles del interior MUCHO más oscuros que la fruta típica
         (o casi negros). Una apertura morfológica borra puntitos y tallos finos.
      3. Solo aceptamos núcleos con un tamaño mínimo (no un poro aislado).
      4. Crecimiento de región: desde cada núcleo nos expandimos a los vecinos
         que sigan siendo oscuros (halo marrón), sin salir del interior.
         Así una zona roja oscura SANA, que no tiene núcleo negro, no se marca.
    """
    dentro_de_fruta = mascara_fruta > 0
    brillo_tipico = float(np.median(brillo[dentro_de_fruta]))

    nucleo_borde = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (EROSION_BORDE_FRUTA, EROSION_BORDE_FRUTA))
    interior = cv2.erode(mascara_fruta, nucleo_borde) > 0

    es_nucleo = (brillo < BRILLO_MAXIMO_NUCLEO_NEGRO) | (brillo < FACTOR_BRILLO_NUCLEO_PODRIDO * brillo_tipico)
    mascara_nucleo = np.where(es_nucleo & interior, 255, 0).astype(np.uint8)
    mascara_nucleo = cv2.morphologyEx(
        mascara_nucleo, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    )

    cantidad, etiquetas, estadisticas, _ = cv2.connectedComponentsWithStats(mascara_nucleo)
    area_minima = AREA_MINIMA_NUCLEO_PODRIDO * np.count_nonzero(dentro_de_fruta)
    nucleos_validos = np.zeros_like(mascara_nucleo)
    for etiqueta in range(1, cantidad):
        if estadisticas[etiqueta, cv2.CC_STAT_AREA] >= area_minima:
            nucleos_validos[etiquetas == etiqueta] = 255

    zona_permitida = np.where(
        (brillo < FACTOR_BRILLO_HALO_PODRIDO * brillo_tipico) & interior, 255, 0
    ).astype(np.uint8)

    # Crecimiento de región (reconstrucción morfológica): dilatar y recortar
    # con la zona permitida hasta que la región deje de crecer.
    region = nucleos_validos
    vecindad = np.ones((3, 3), np.uint8)
    while True:
        region_nueva = cv2.dilate(region, vecindad) & zona_permitida
        if np.array_equal(region_nueva, region):
            return region_nueva > 0
        region = region_nueva


# [OBJETIVO 2] [CRITERIO 5] Máscara de manchas (zonas oscuras y marrones).
def calcular_mascara_manchas(imagen_hsv, mascara_fruta, mapa_textura):
    """
    Devuelve una máscara con los píxeles de deterioro DENTRO de la fruta.

    Consideramos mancha a:
      - Píxeles casi negros, o oscuros y poco saturados (podredumbre, moho).
        Una sombra roja intensa de manzana NO cuenta: es color sano.
      - Píxeles marrones: matiz entre naranja y amarillo pero con brillo
        medio-bajo. Una banana fresca es amarilla y BRILLANTE; cuando se
        pudre, ese mismo amarillo se vuelve marrón (pierde brillo).
      - Moho: blanco o gris-azulado (sin color), rugoso y dentro de la fruta.
      - Pudrición profunda: hueco negro + halo oscuro (ver detectar_pudricion_profunda).
    """
    matiz, saturacion, brillo = cv2.split(imagen_hsv)

    es_mancha_oscura = (brillo < BRILLO_NEGRO_ABSOLUTO) | (
        (brillo < BRILLO_MAXIMO_MANCHA_OSCURA) & (saturacion < SATURACION_MAXIMA_MANCHA_OSCURA)
    )
    es_mancha_marron = (
        (matiz >= MATIZ_MINIMO_MARRON)
        & (matiz <= MATIZ_MAXIMO_MARRON)
        & (saturacion > SATURACION_MINIMA_MARRON)
        & (brillo < BRILLO_MAXIMO_MARRON)
    )
    es_moho = calcular_mascara_moho(imagen_hsv, mascara_fruta) > 0
    dentro_de_fruta = mascara_fruta > 0

    es_pudricion_profunda = detectar_pudricion_profunda(brillo, mascara_fruta)

    es_mancha = es_mancha_oscura | es_mancha_marron | es_moho | es_pudricion_profunda
    mascara_manchas = np.where(es_mancha & dentro_de_fruta, 255, 0)
    return mascara_manchas.astype(np.uint8)


# [OBJETIVO 2] [CRITERIO 5] Máscara de moho, calculada aparte de las manchas.
def calcular_mascara_moho(imagen_hsv, mascara_fruta):
    """
    Píxeles de MOHO dentro de la fruta: gris / blanco sucio, o verde-azulado.

    Tres filtros para no confundirlo con otra cosa (medidos en el dataset):
      1. Color NEUTRO en Lab (a <= 2): las pecas cafés del banano maduro
         también son poco saturadas, pero tiran a rojo (a = 3 a 9).
      2. Se ignora un borde de 7 px: ahí la cáscara se mezcla con el fondo
         blanco y se ve gris aunque la fruta esté sana.
      3. Cada zona gris debe ser GRANDE (>= 0,4 % de la fruta), entrar hacia
         el interior (>= 18 px del borde) y NO estar centrada en el cuarto
         inferior de la fruta: la sombra que la fruta deja sobre la mesa
         también es gris, pero siempre queda abajo y pegada al borde.
    """
    matiz, saturacion, brillo = cv2.split(imagen_hsv)
    nucleo = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * EROSION_BORDE_MOHO + 1,) * 2)
    interior = cv2.erode(mascara_fruta, nucleo) > 0
    brillo_medio = (brillo >= BRILLO_MINIMO_MOHO) & (brillo <= BRILLO_MAXIMO_MOHO)
    es_gris = saturacion < SATURACION_MAXIMA_MOHO
    es_verde_azulado = (
        (matiz >= MATIZ_MINIMO_MOHO_VERDE) & (matiz <= MATIZ_MAXIMO_MOHO_VERDE)
        & (saturacion < SATURACION_MAXIMA_MOHO_VERDE)
    )
    imagen_bgr = cv2.cvtColor(imagen_hsv, cv2.COLOR_HSV2BGR)
    canal_a = cv2.cvtColor(imagen_bgr, cv2.COLOR_BGR2LAB)[:, :, 1].astype(np.int16) - 128
    es_neutro = canal_a <= LAB_A_MAXIMO_MOHO
    candidato = np.where((es_gris | es_verde_azulado) & es_neutro & brillo_medio & interior, 255, 0).astype(np.uint8)

    # Distancia de cada píxel al borde de la fruta (transformada de distancia).
    distancia_al_borde = cv2.distanceTransform(mascara_fruta, cv2.DIST_L2, 5)
    area_minima = AREA_MINIMA_ZONA_MOHO * max(np.count_nonzero(mascara_fruta), 1)
    _, y_fruta, _, alto_fruta = cv2.boundingRect(mascara_fruta)
    limite_sombra_y = y_fruta + FRACCION_ZONA_SOMBRA * alto_fruta
    cantidad, etiquetas, estadisticas, centros = cv2.connectedComponentsWithStats(candidato)
    mascara_moho = np.zeros_like(candidato)
    for etiqueta in range(1, cantidad):
        if estadisticas[etiqueta, cv2.CC_STAT_AREA] < area_minima:
            continue
        if centros[etiqueta][1] > limite_sombra_y:
            continue  # zona centrada abajo: sombra de apoyo
        zona = etiquetas == etiqueta
        if distancia_al_borde[zona].max() >= PROFUNDIDAD_MINIMA_MOHO_PX:
            mascara_moho[zona] = 255
    return mascara_moho


# [OBJETIVO 2] porcentaje_manchas = píxeles de mancha / píxeles de fruta × 100.
def calcular_porcentaje_manchas(mascara_manchas, mascara_fruta):
    """porcentaje_manchas = 100 * (píxeles de mancha) / (píxeles de fruta)."""
    area_fruta = int(np.count_nonzero(mascara_fruta))
    if area_fruta == 0:
        return 0.0
    area_manchas = int(np.count_nonzero(mascara_manchas))
    return round(100.0 * area_manchas / area_fruta, 2)


# ---------------------------------------------------------------------------
# 4. Características para la red neuronal
# ---------------------------------------------------------------------------
# El vector tiene 223 números agrupados en 5 bloques (cada uno responde una
# pregunta distinta que ayuda a reconocer la fruta):
#   A. Color general (44)      -> ¿de qué colores es la fruta? ¿qué forma tiene?
#   B. Color de la cáscara SANA (29) -> ¿de qué color era antes de pudrirse?
#   C. Forma redonda/alargada (3)    -> circularidad, extensión, excentricidad.
#   D. Textura (3)              -> la naranja tiene poros; la manzana es lisa.
#   E. Histograma de bordes (144)    -> silueta y dirección de los bordes.
#
# ¿Por qué se agregaron B, C, D y E? La primera versión (solo el bloque A)
# confundía naranjas podridas con bananos: al pudrirse, TODA la cáscara se
# vuelve café y los promedios de color se parecen. Pero la parte que sigue
# sana conserva su color original y la silueta redonda no cambia.

def _histograma_normalizado(canal, mascara, numero_bins, rango_maximo):
    """Histograma de un canal SOLO sobre la fruta, normalizado para sumar 1.

    Normalizamos para que una fruta grande y una pequeña sean comparables:
    importa la PROPORCIÓN de cada color, no la cantidad de píxeles.
    """
    histograma = cv2.calcHist([canal], [0], mascara, [numero_bins], [0, rango_maximo]).flatten()
    total = histograma.sum()
    return histograma / total if total > 0 else histograma


def obtener_nombres_caracteristicas():
    """Nombres legibles de cada posición del vector (útil para explicar el modelo)."""
    nombres = [f"hist_matiz_{i}" for i in range(BINS_MATIZ)]
    nombres += [f"hist_saturacion_{i}" for i in range(BINS_SATURACION)]
    nombres += [f"hist_brillo_{i}" for i in range(BINS_BRILLO)]
    nombres += [
        "media_matiz", "media_saturacion", "media_brillo",
        "desv_matiz", "desv_saturacion", "desv_brillo",
        "relacion_aspecto", "solidez", "fraccion_area", "porcentaje_manchas",
    ]
    nombres += [
        "sana_matiz_coseno", "sana_matiz_seno", "fruta_matiz_coseno", "fruta_matiz_seno",
        "sana_lab_L", "sana_lab_a", "sana_lab_b", "sana_lab_desv_a", "sana_lab_desv_b",
        "sana_lab_mediana_a", "sana_lab_mediana_b",
    ]
    nombres += [f"sana_hist_matiz_{i}" for i in range(BINS_MATIZ)]
    nombres += ["circularidad", "extension", "excentricidad"]
    nombres += ["textura_media", "textura_desv", "laplaciano_medio"]
    total_bordes = CELDAS_POR_LADO_BORDES * CELDAS_POR_LADO_BORDES * DIRECCIONES_BORDES
    nombres += [f"bordes_{i}" for i in range(total_bordes)]
    nombres += ["porcentaje_moho"]
    nombres += [f"mobilenetv2_{i}" for i in range(TAMANO_EMBEDDING)]
    return nombres


def _caracteristicas_color_general(imagen_hsv, mascara_fruta, contornos_fruta, porcentaje_manchas):
    """
    Bloque A (44 números, la versión original):
    - Histogramas H, S, V: DISTRIBUCIÓN de colores de la fruta.
    - Medias y desviaciones de H, S, V: color típico y qué tan uniforme es.
    - Relación de aspecto: el banano es alargado (lejos de 1).
    - Solidez (área / envolvente convexa): el banano es curvo (solidez menor).
    - Fracción de área y porcentaje de manchas: contexto adicional.
    """
    matiz, saturacion, brillo = cv2.split(imagen_hsv)

    hist_matiz = _histograma_normalizado(matiz, mascara_fruta, BINS_MATIZ, 180)
    hist_saturacion = _histograma_normalizado(saturacion, mascara_fruta, BINS_SATURACION, 256)
    hist_brillo = _histograma_normalizado(brillo, mascara_fruta, BINS_BRILLO, 256)

    pixeles_fruta = imagen_hsv[mascara_fruta > 0].astype(np.float32)
    medias = pixeles_fruta.mean(axis=0) / np.array([180, 255, 255])
    desviaciones = pixeles_fruta.std(axis=0) / np.array([180, 255, 255])

    contorno_principal = max(contornos_fruta, key=cv2.contourArea)
    (_, _), (lado_a, lado_b), _ = cv2.minAreaRect(contorno_principal)
    relacion_aspecto = max(lado_a, lado_b) / max(min(lado_a, lado_b), 1.0)

    area_contorno = cv2.contourArea(contorno_principal)
    area_envolvente = cv2.contourArea(cv2.convexHull(contorno_principal))
    solidez = area_contorno / area_envolvente if area_envolvente > 0 else 0.0

    fraccion_area = np.count_nonzero(mascara_fruta) / mascara_fruta.size

    forma_y_manchas = np.array([relacion_aspecto, solidez, fraccion_area, porcentaje_manchas / 100.0])
    return np.concatenate([hist_matiz, hist_saturacion, hist_brillo, medias, desviaciones, forma_y_manchas])


def _caracteristicas_cascara_sana(imagen_bgr, imagen_hsv, mascara_fruta, mascara_manchas):
    """
    Bloque B (29 números): el color de la parte que NO tiene manchas.

    - Matiz como ángulo (coseno y seno): el matiz es circular, el rojo está
      en 0 y también en 179. Promediar números daría ~90 (verde) para una
      manzana roja; promediar el ángulo da correctamente "rojo".
    - Espacio Lab: 'a' mide rojo-verde y 'b' amarillo-azul. Naranja = a y b
      altos; banano = b alto con a cercano a 0; manzana roja = a muy alto.
    - Histograma de matiz solo de la cáscara sana.
    """
    matiz = imagen_hsv[:, :, 0]
    saturacion = imagen_hsv[:, :, 1]
    dentro_de_fruta = mascara_fruta > 0
    cascara_sana = dentro_de_fruta & (mascara_manchas == 0)
    if np.count_nonzero(cascara_sana) < 50:  # fruta casi toda podrida
        cascara_sana = dentro_de_fruta

    angulo_sana = matiz[cascara_sana].astype(np.float32) * 2 * np.pi / 180
    peso_color = saturacion[cascara_sana].astype(np.float32) / 255 + 1e-6
    angulo_fruta = matiz[dentro_de_fruta].astype(np.float32) * 2 * np.pi / 180
    matiz_circular = [
        np.average(np.cos(angulo_sana), weights=peso_color), np.average(np.sin(angulo_sana), weights=peso_color),
        np.cos(angulo_fruta).mean(), np.sin(angulo_fruta).mean(),
    ]

    imagen_lab = cv2.cvtColor(imagen_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    canal_l = imagen_lab[:, :, 0][cascara_sana]
    canal_a = imagen_lab[:, :, 1][cascara_sana] - 128
    canal_b = imagen_lab[:, :, 2][cascara_sana] - 128
    color_lab = [
        canal_l.mean() / 255, canal_a.mean() / 128, canal_b.mean() / 128,
        canal_a.std() / 128, canal_b.std() / 128,
        np.median(canal_a) / 128, np.median(canal_b) / 128,
    ]

    mascara_sana = np.where(cascara_sana, 255, 0).astype(np.uint8)
    hist_matiz_sana = _histograma_normalizado(matiz, mascara_sana, BINS_MATIZ, 180)
    return np.concatenate([matiz_circular, color_lab, hist_matiz_sana])


def _caracteristicas_forma(contornos_fruta):
    """
    Bloque C (3 números):
    - Circularidad = 4π·área / perímetro². Un círculo perfecto da 1.
    - Extensión = área / área del rectángulo que la encierra.
    - Excentricidad de la elipse ajustada: 0 = círculo, cerca de 1 = alargada.
    """
    contorno = max(contornos_fruta, key=cv2.contourArea)
    area = cv2.contourArea(contorno)
    perimetro = cv2.arcLength(contorno, True)
    circularidad = 4 * np.pi * area / max(perimetro * perimetro, 1)
    _, _, ancho, alto = cv2.boundingRect(contorno)
    extension = area / max(ancho * alto, 1)
    excentricidad = 0.0
    if len(contorno) >= 5:  # fitEllipse necesita al menos 5 puntos
        (_, _), (eje_a, eje_b), _ = cv2.fitEllipse(contorno)
        excentricidad = np.sqrt(max(0.0, 1 - (min(eje_a, eje_b) / max(eje_a, eje_b, 1)) ** 2))
    return np.array([circularidad, extension, excentricidad])


def _caracteristicas_textura(imagen_bgr, mascara_fruta, mapa_textura):
    """
    Bloque D (3 números): rugosidad del INTERIOR de la fruta (se erosiona la
    máscara para no medir el contorno). Laplaciano = cambios bruscos de brillo,
    alto en la cáscara porosa de la naranja.
    """
    interior = cv2.erode(mascara_fruta, np.ones((EROSION_TEXTURA, EROSION_TEXTURA), np.uint8)) > 0
    if np.count_nonzero(interior) < 50:
        interior = mascara_fruta > 0
    gris = cv2.cvtColor(imagen_bgr, cv2.COLOR_BGR2GRAY)
    laplaciano = cv2.Laplacian(gris, cv2.CV_32F)
    return np.array([
        mapa_textura[interior].mean() / 50, mapa_textura[interior].std() / 50,
        np.abs(laplaciano[interior]).mean() / 50,
    ])


def recortar_fruta_cuadrada(imagen_bgr, mascara_fruta, contornos_fruta):
    """Recorte cuadrado centrado en la fruta, con el fondo pintado de blanco."""
    contorno = max(contornos_fruta, key=cv2.contourArea)
    x, y, ancho, alto = cv2.boundingRect(contorno)
    lado = max(ancho, alto)
    centro_x, centro_y = x + ancho // 2, y + alto // 2
    lienzo = np.full((lado, lado, 3), 255, np.uint8)
    solo_fruta = imagen_bgr.copy()
    solo_fruta[mascara_fruta == 0] = 255

    x0, y0 = centro_x - lado // 2, centro_y - lado // 2
    x_ini, y_ini = max(x0, 0), max(y0, 0)
    x_fin, y_fin = min(x0 + lado, imagen_bgr.shape[1]), min(y0 + lado, imagen_bgr.shape[0])
    lienzo[y_ini - y0:y_fin - y0, x_ini - x0:x_fin - x0] = solo_fruta[y_ini:y_fin, x_ini:x_fin]
    return lienzo


def _histograma_de_bordes(recorte_bgr):
    """
    Bloque E (144 números): HOG simplificado (Histograma de Gradientes Orientados).

    1. Sobel calcula, en cada píxel, cuánto cambia el brillo en x y en y.
    2. Con eso se obtiene la fuerza del borde (magnitud) y su dirección (0-180°).
    3. En cada celda de 16x16 px se suma la fuerza de los bordes por dirección.
    Una naranja da bordes en TODAS las direcciones (círculo); un banano, bordes
    largos casi paralelos. Así la red "ve" la silueta aunque el color engañe.
    """
    gris = cv2.cvtColor(recorte_bgr, cv2.COLOR_BGR2GRAY)
    gris = cv2.resize(gris, (LADO_RECORTE_BORDES, LADO_RECORTE_BORDES), interpolation=cv2.INTER_AREA)
    gris = gris.astype(np.float32)
    gradiente_x = cv2.Sobel(gris, cv2.CV_32F, 1, 0, ksize=3)
    gradiente_y = cv2.Sobel(gris, cv2.CV_32F, 0, 1, ksize=3)
    magnitud = np.hypot(gradiente_x, gradiente_y)
    direccion = np.degrees(np.arctan2(gradiente_y, gradiente_x)) % 180
    grados_por_direccion = 180 / DIRECCIONES_BORDES
    indice_direccion = np.minimum((direccion / grados_por_direccion).astype(int), DIRECCIONES_BORDES - 1)

    lado_celda = LADO_RECORTE_BORDES // CELDAS_POR_LADO_BORDES
    histogramas = []
    for fila in range(CELDAS_POR_LADO_BORDES):
        for columna in range(CELDAS_POR_LADO_BORDES):
            celda = (slice(fila * lado_celda, (fila + 1) * lado_celda),
                     slice(columna * lado_celda, (columna + 1) * lado_celda))
            histograma = np.bincount(indice_direccion[celda].ravel(), weights=magnitud[celda].ravel(),
                                     minlength=DIRECCIONES_BORDES)
            histogramas.append(histograma / (np.linalg.norm(histograma) + 1e-6))
    return np.concatenate(histogramas)


# [OBJETIVO 2] Vector de entrada de la red neuronal (color, forma, textura + CNN).
def extraer_caracteristicas(imagen_bgr, imagen_hsv, mascara_fruta, contornos_fruta,
                            mascara_manchas, mapa_textura, porcentaje_manchas, porcentaje_moho):
    """
    Construye el vector de 1504 números que "ve" la red neuronal:
      - Bloques A-E (223): características explicables de color, forma,
        textura y bordes calculadas con OpenCV.
      - % de moho (1).
      - Bloque F (1280): lo que "ve" MobileNetV2, una CNN preentrenada
        (transfer learning, ver extractor_cnn.py). Es lo que distingue una
        manzana roja de una naranja aunque sus colores se parezcan.
    """
    recorte = recortar_fruta_cuadrada(imagen_bgr, mascara_fruta, contornos_fruta)
    return np.concatenate([
        _caracteristicas_color_general(imagen_hsv, mascara_fruta, contornos_fruta, porcentaje_manchas),
        _caracteristicas_cascara_sana(imagen_bgr, imagen_hsv, mascara_fruta, mascara_manchas),
        _caracteristicas_forma(contornos_fruta),
        _caracteristicas_textura(imagen_bgr, mascara_fruta, mapa_textura),
        _histograma_de_bordes(recorte),
        [porcentaje_moho / 100.0],
        extraer_embedding(recorte),
    ]).astype(np.float32)


# ---------------------------------------------------------------------------
# 5. Imagen anotada para mostrar en la web
# ---------------------------------------------------------------------------

def generar_imagen_anotada_base64(imagen_bgr, contornos_fruta, mascara_manchas):
    """
    Dibuja sobre la foto:
      - Las manchas pintadas en rojo semitransparente.
      - El contorno de la fruta en verde.
    y la devuelve como texto base64 (PNG) para insertarla directo en HTML:
      <img src="data:image/png;base64,...">
    """
    anotada = imagen_bgr.copy()

    capa_roja = anotada.copy()
    capa_roja[mascara_manchas > 0] = (0, 0, 255)  # rojo en BGR
    anotada = cv2.addWeighted(capa_roja, 0.55, anotada, 0.45, 0)

    cv2.drawContours(anotada, contornos_fruta, -1, (0, 200, 0), thickness=2)

    exito, buffer_png = cv2.imencode(".png", anotada)
    if not exito:
        return ""
    return base64.b64encode(buffer_png.tobytes()).decode("ascii")


# ---------------------------------------------------------------------------
# 6. Firma visual para detectar fotos duplicadas
# ---------------------------------------------------------------------------

# Dos fotos con correlación >= 0,955 son la MISMA fruta fotografiada (Kaggle
# repite algunas fotos con otro nombre de archivo o con otro recorte).
UMBRAL_CORRELACION_DUPLICADO = 0.955
LADO_FIRMA = 32


def calcular_firma_visual(origen):
    """
    "Huella" de la foto: la fruta recortada, en gris, reducida a 32x32 y
    normalizada (media 0, desviación 1). Se guardan también sus versiones
    volteadas, porque Kaggle incluye copias espejadas de la misma foto.
    Devuelve una lista de 4 matrices, o None si no se encuentra la fruta.
    """
    imagen_bgr = redimensionar_para_analisis(cargar_imagen_bgr(origen))
    _, contornos_fruta, _, _ = segmentar_fruta(imagen_bgr)
    if not contornos_fruta:
        return None
    x, y, ancho, alto = cv2.boundingRect(max(contornos_fruta, key=cv2.contourArea))
    gris = cv2.cvtColor(imagen_bgr[y:y + alto, x:x + ancho], cv2.COLOR_BGR2GRAY)
    firma = cv2.resize(gris, (LADO_FIRMA, LADO_FIRMA), interpolation=cv2.INTER_AREA).astype(np.float32)
    firma = (firma - firma.mean()) / (firma.std() + 1e-6)
    return [firma, cv2.flip(firma, 0), cv2.flip(firma, 1), cv2.flip(firma, -1)]


def son_fotos_duplicadas(firma_a, firma_b):
    """True si la correlación entre las dos huellas (en cualquier volteo) es muy alta."""
    if firma_a is None or firma_b is None:
        return False
    correlacion = max(float(np.mean(firma_a[0] * variante)) for variante in firma_b)
    return correlacion >= UMBRAL_CORRELACION_DUPLICADO


# ---------------------------------------------------------------------------
# 7. Función principal (la que usarán los demás scripts y Flask)
# ---------------------------------------------------------------------------

# [OBJETIVO 2] FUNCIÓN PRINCIPAL de la visión artificial (la llama app.py).
def analizar_imagen(origen, incluir_imagen_anotada=True):
    """
    Analiza una foto completa.

    Parámetros:
        origen: ruta del archivo (str/Path), bytes de la imagen o un arreglo
            numpy BGR ya cargado (lo usa el aumento de datos al entrenar).
        incluir_imagen_anotada: si es False se omite el base64 (más rápido
            al entrenar con cientos de fotos).

    Devuelve un diccionario:
        segmentacion_valida  -> True si se encontró una fruta razonable.
        fraccion_area_fruta  -> qué parte de la imagen ocupa la fruta (0 a 1).
        porcentaje_manchas   -> % de la fruta con deterioro visible.
        caracteristicas      -> vector numpy para la red neuronal (o None).
        imagen_anotada_base64-> PNG en base64 (o "" si no se pidió).
    """
    imagen_bgr = redimensionar_para_analisis(cargar_imagen_bgr(origen))
    mascara_fruta, contornos_fruta, imagen_hsv, mapa_textura = segmentar_fruta(imagen_bgr)

    fraccion_area = np.count_nonzero(mascara_fruta) / mascara_fruta.size
    # Si casi no hay fruta (<5 %) o "todo" es fruta (>98 %, fondo no blanco),
    # la segmentación no es confiable.
    segmentacion_valida = bool(contornos_fruta) and 0.05 <= fraccion_area <= 0.98

    if not segmentacion_valida:
        return {
            "segmentacion_valida": False,
            "fraccion_area_fruta": round(float(fraccion_area), 4),
            "porcentaje_manchas": 0.0,
            "porcentaje_moho": 0.0,
            "caracteristicas": None,
            "imagen_anotada_base64": "",
        }

    mascara_manchas = calcular_mascara_manchas(imagen_hsv, mascara_fruta, mapa_textura)
    porcentaje_manchas = calcular_porcentaje_manchas(mascara_manchas, mascara_fruta)
    # El moho se reporta APARTE: aunque sea poco, la fruta ya no es comestible.
    porcentaje_moho = calcular_porcentaje_manchas(calcular_mascara_moho(imagen_hsv, mascara_fruta), mascara_fruta)
    caracteristicas = extraer_caracteristicas(
        imagen_bgr, imagen_hsv, mascara_fruta, contornos_fruta,
        mascara_manchas, mapa_textura, porcentaje_manchas, porcentaje_moho,
    )

    imagen_anotada = ""
    if incluir_imagen_anotada:
        imagen_anotada = generar_imagen_anotada_base64(imagen_bgr, contornos_fruta, mascara_manchas)

    return {
        "segmentacion_valida": True,
        "fraccion_area_fruta": round(float(fraccion_area), 4),
        "porcentaje_manchas": porcentaje_manchas,
        "porcentaje_moho": porcentaje_moho,
        "caracteristicas": caracteristicas,
        "imagen_anotada_base64": imagen_anotada,
    }
