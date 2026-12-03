"""
reglas_estado.py - Reglas de diagnóstico de NutriVision (única fuente de verdad).

¿Por qué un archivo aparte?
    Las MISMAS reglas las usan app.py (servidor), entrenar_modelo.py (para
    medir el acierto de estado) y el firmware del ESP32. Si cada archivo tuviera
    sus propios números, tarde o temprano se desincronizarían.

Los tres estados:
    FRESCA  -> recién comprada, cáscara sana.
    MADURA  -> en su punto o con manchas/pecas, pero TODAVÍA COMESTIBLE.
    PODRIDA -> moho o descomposición: NO APTA PARA EL CONSUMO.

Reglas (basta con que UN indicador supere su límite para subir de nivel):
    1. Moho >= 8 %                         -> PODRIDA (aunque el resto se vea bien)
    2. Banano (sus pecas SÍ son madurez):
         gas < 1500 y manchas < 15 %       -> FRESCA
         gas < 2500 y manchas < 52 %       -> MADURA
         cualquier otro caso               -> PODRIDA
    3. Manzana y naranja (una mancha café en ellas ya es PUDRICIÓN):
         manchas >= 15 %                   -> PODRIDA
         gas < 1500                        -> FRESCA
         gas < 2500                        -> MADURA (la detecta el MQ-135)
         gas >= 2500                       -> PODRIDA

¿Por qué la madurez de la manzana y la naranja la mide el GAS y no la cámara?
    Al madurar, la fruta libera más compuestos volátiles (etileno, alcoholes,
    ésteres) ANTES de que cambie su cáscara. Una manzana madura se ve casi
    igual que una fresca; cuando ya tiene una mancha café o moho, la mancha
    es pudrición. Además, el dataset de Kaggle solo tiene manzanas y naranjas
    frescas o podridas: no existen fotos de "maduras pero comestibles".
    El banano es distinto: sus pecas cafés aparecen al madurar y todavía se
    puede comer (puede tener 40-50 % de la cáscara con pecas).

¿Por qué el moho tiene su propia regla?
    Una naranja con una capa de moho gris puede tener solo 25-30 % de la
    cáscara afectada y el resto naranja brillante. El moho es descomposición:
    ya no se puede comer. 8 % deja margen: en las fotos frescas el máximo
    medido es 5 % (sombras o fondos de madera que se cuelan como gris).

Son parámetros experimentales del prototipo, no límites científicos.
"""

# [CRITERIO 8] Única fuente de verdad: mismos umbrales que la sección 3 del firmware.
PESO_MINIMO_FRUTA_G = 10
GAS_LIMITE_FRESCA = 1500
GAS_LIMITE_MADURA = 2500
MANCHAS_LIMITE_FRESCA = 15.0
MANCHAS_LIMITE_MADURA = 35.0  # se conserva por compatibilidad; manzana/naranja usan la regla 3
MANCHAS_LIMITE_MADURA_BANANO = 52.0
MOHO_LIMITE_PODRIDA = 8.0

ESTADOS = ["FRESCA", "MADURA", "PODRIDA"]

# Texto que acompaña a cada estado en la web, el bot y la OLED.
DESCRIPCION_ESTADO = {
    "FRESCA": "Apta para el consumo",
    "MADURA": "Apta: consumir pronto",
    "PODRIDA": "No apta para el consumo",
}


def obtener_limite_manchas_madura(fruta):
    """Límite superior de manchas para seguir siendo MADURA según la fruta."""
    return MANCHAS_LIMITE_MADURA_BANANO if fruta == "Banano" else MANCHAS_LIMITE_MADURA


def fruta_madura_se_ve(fruta):
    """True solo para el banano: es la única fruta cuya madurez se VE (pecas)."""
    return fruta == "Banano"


# [OBJETIVO 3] [CRITERIO 6] [CRITERIO 8] Reglas FRESCA / MADURA / PODRIDA (en el firmware: clasificarEstado()).
def diagnosticar_estado(gas_adc, porcentaje_manchas, fruta, peso_gramos=None, porcentaje_moho=0.0):
    """Estado fusionado: gas del MQ-135 + manchas y moho de la cámara (+ fruta)."""
    if peso_gramos is not None and peso_gramos <= PESO_MINIMO_FRUTA_G:
        return "ESPERA"
    if porcentaje_moho >= MOHO_LIMITE_PODRIDA:
        return "PODRIDA"
    if not fruta_madura_se_ve(fruta) and porcentaje_manchas >= MANCHAS_LIMITE_FRESCA:
        return "PODRIDA"
    if gas_adc < GAS_LIMITE_FRESCA and porcentaje_manchas < MANCHAS_LIMITE_FRESCA:
        return "FRESCA"
    if gas_adc < GAS_LIMITE_MADURA and porcentaje_manchas < obtener_limite_manchas_madura(fruta):
        return "MADURA"
    return "PODRIDA"


def diagnosticar_estado_solo_vision(porcentaje_manchas, fruta, porcentaje_moho=0.0):
    """Estado usando SOLO la cámara (sin gas). La cámara solo puede decir
    MADURA en el banano; en manzana y naranja dice FRESCA o PODRIDA."""
    if porcentaje_moho >= MOHO_LIMITE_PODRIDA:
        return "PODRIDA"
    if porcentaje_manchas < MANCHAS_LIMITE_FRESCA:
        return "FRESCA"
    if fruta_madura_se_ve(fruta) and porcentaje_manchas < MANCHAS_LIMITE_MADURA_BANANO:
        return "MADURA"
    return "PODRIDA"
