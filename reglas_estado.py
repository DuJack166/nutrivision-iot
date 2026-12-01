"""
reglas_estado.py - Reglas de diagnóstico de NutriVision (única fuente de verdad).

¿Por qué un archivo aparte?
    Las MISMAS reglas las usan app.py (servidor), entrenar_modelo.py (para
    medir el acierto de estado) y el firmware del ESP32. Si cada archivo tuviera
    sus propios números, tarde o temprano se desincronizarían.

Reglas (basta con que UN indicador supere su límite para subir de nivel):
    FRESCA      -> gas < 1500  Y  manchas < 15 %
    MADURA      -> gas < 2500  Y  manchas < 35 %   (banano: < 52 %)
    SOBREMADURA -> cualquier otro caso

¿Por qué el banano tiene un límite de manchas distinto?
    La cáscara del banano se llena de pecas marrones al madurar: un banano
    maduro, todavía comestible, puede tener 40-50 % de cáscara manchada.
    En la manzana y la naranja ese nivel ya indica pudrición. Medido sobre el
    dataset de Kaggle: los bananos podridos MÁS LEVES tienen 20-48 % de manchas.

Son parámetros experimentales del prototipo, no límites científicos.
"""

PESO_MINIMO_FRUTA_G = 10
GAS_LIMITE_FRESCA = 1500
GAS_LIMITE_MADURA = 2500
MANCHAS_LIMITE_FRESCA = 15.0
MANCHAS_LIMITE_MADURA = 35.0
MANCHAS_LIMITE_MADURA_BANANO = 52.0

ESTADOS = ["FRESCA", "MADURA", "SOBREMADURA"]


def obtener_limite_manchas_madura(fruta):
    """Límite superior de manchas para seguir siendo MADURA según la fruta."""
    return MANCHAS_LIMITE_MADURA_BANANO if fruta == "Banano" else MANCHAS_LIMITE_MADURA


def diagnosticar_estado(gas_adc, porcentaje_manchas, fruta, peso_gramos=None):
    """Estado fusionado: gas del MQ-135 + manchas de la cámara (+ fruta)."""
    if peso_gramos is not None and peso_gramos <= PESO_MINIMO_FRUTA_G:
        return "ESPERA"
    if gas_adc < GAS_LIMITE_FRESCA and porcentaje_manchas < MANCHAS_LIMITE_FRESCA:
        return "FRESCA"
    if gas_adc < GAS_LIMITE_MADURA and porcentaje_manchas < obtener_limite_manchas_madura(fruta):
        return "MADURA"
    return "SOBREMADURA"


def diagnosticar_estado_solo_vision(porcentaje_manchas, fruta):
    """Estado usando SOLO la cámara (sin gas). Sirve para mostrar con
    transparencia cuánto aporta la visión por sí sola."""
    if porcentaje_manchas < MANCHAS_LIMITE_FRESCA:
        return "FRESCA"
    if porcentaje_manchas < obtener_limite_manchas_madura(fruta):
        return "MADURA"
    return "SOBREMADURA"
