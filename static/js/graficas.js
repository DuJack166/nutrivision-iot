/**
 * graficas.js - Gráficas históricas en tiempo real con Chart.js.
 *
 * Dos gráficas:
 *   1. Peso medido por la báscula (gramos).
 *   2. Gas del MQ-135 en código ADC (eje izquierdo) y su voltaje (eje derecho).
 *
 * Chart.js se carga como script global (window.Chart) desde static/vendor.
 */

const COLOR_TEXTO = "#9aa6b2";
const COLOR_REJILLA = "rgba(255,255,255,0.06)";
const COLOR_PESO = "#a3e635";
const COLOR_GAS = "#fbbf24";
const COLOR_VOLTAJE = "#60a5fa";

let graficaPeso = null;
let graficaGas = null;

/** Configuración común a las dos gráficas (estilo oscuro, sin animación pesada). */
function opcionesBase(tituloEjeY) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: { duration: 250 },
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { labels: { color: COLOR_TEXTO, boxWidth: 10, boxHeight: 10, font: { size: 11 } } },
      tooltip: { backgroundColor: "#1b2129", borderColor: "#34404d", borderWidth: 1 },
    },
    scales: {
      x: {
        ticks: { color: COLOR_TEXTO, maxTicksLimit: 6, font: { size: 10 } },
        grid: { color: COLOR_REJILLA },
      },
      y: {
        title: { display: true, text: tituloEjeY, color: COLOR_TEXTO, font: { size: 11 } },
        ticks: { color: COLOR_TEXTO, font: { size: 10 } },
        grid: { color: COLOR_REJILLA },
        beginAtZero: true,
      },
    },
  };
}

/** Crea una serie de línea con relleno suave. */
function crearSerie(etiqueta, color, ejeY = "y") {
  return {
    label: etiqueta,
    data: [],
    borderColor: color,
    backgroundColor: color + "22",
    fill: ejeY === "y",
    tension: 0.3,
    pointRadius: 0,
    borderWidth: 2,
    yAxisID: ejeY,
  };
}

// [OBJETIVO 5] Gráficas históricas de peso y gas (Chart.js).
export function crearGraficas() {
  const Chart = window.Chart;

  graficaPeso = new Chart(document.getElementById("grafica-peso"), {
    type: "line",
    data: { labels: [], datasets: [crearSerie("Peso (g)", COLOR_PESO)] },
    options: opcionesBase("Peso (g)"),
  });

  const opcionesGas = opcionesBase("Gas (ADC 0-4095)");
  opcionesGas.scales.y.max = 4095;  // rango completo del ADC de 12 bits
  opcionesGas.scales.y2 = {
    position: "right",
    min: 0,
    max: 3.3,
    title: { display: true, text: "Voltaje (V)", color: COLOR_TEXTO, font: { size: 11 } },
    ticks: { color: COLOR_TEXTO, font: { size: 10 } },
    grid: { drawOnChartArea: false },
  };

  graficaGas = new Chart(document.getElementById("grafica-gas"), {
    type: "line",
    data: {
      labels: [],
      datasets: [crearSerie("Gas ADC", COLOR_GAS), crearSerie("Voltaje (V)", COLOR_VOLTAJE, "y2")],
    },
    options: opcionesGas,
  });
}

/** Convierte una marca de tiempo Unix en "hh:mm:ss". */
function formatearHora(marcaTiempo) {
  return new Date(marcaTiempo * 1000).toLocaleTimeString("es-CO", { hour12: false });
}

const PUNTOS_MAXIMOS_EN_VIVO = 120;
let ultimoPuntoEnVivoMs = 0;

/**
 * Agrega UN punto que llegó por MQTT directamente desde el ESP32 (sin pasar
 * por el servidor). Máximo 4 puntos por segundo para que la gráfica no se
 * sature; se conservan los últimos 120 (~30 s).
 */
export function agregarPuntoEnVivo(punto) {
  if (!graficaPeso || !graficaGas) return;
  const ahora = performance.now();
  if (ahora - ultimoPuntoEnVivoMs < 250) return;
  ultimoPuntoEnVivoMs = ahora;

  const etiqueta = formatearHora(Date.now() / 1000);
  const series = [
    [graficaPeso, [punto.peso_gramos]],
    [graficaGas, [punto.gas_adc, punto.voltaje_adc]],
  ];
  for (const [grafica, valores] of series) {
    grafica.data.labels.push(etiqueta);
    valores.forEach((valor, indice) => grafica.data.datasets[indice].data.push(valor));
    if (grafica.data.labels.length > PUNTOS_MAXIMOS_EN_VIVO) {
      grafica.data.labels.shift();
      grafica.data.datasets.forEach((serie) => serie.data.shift());
    }
    grafica.update("none");
  }
}

/** Reemplaza los datos de ambas gráficas con el historial recibido del servidor. */
export function actualizarGraficas(historial) {
  if (!graficaPeso || !graficaGas) return;
  const etiquetas = historial.map((punto) => formatearHora(punto.marca_tiempo));

  graficaPeso.data.labels = etiquetas;
  graficaPeso.data.datasets[0].data = historial.map((punto) => punto.peso_gramos);

  graficaGas.data.labels = etiquetas;
  graficaGas.data.datasets[0].data = historial.map((punto) => punto.gas_adc);
  graficaGas.data.datasets[1].data = historial.map((punto) => punto.voltaje_adc);

  graficaPeso.update("none");
  graficaGas.update("none");
}
