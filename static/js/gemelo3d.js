/**
 * gemelo3d.js - Gemelo Digital 3D del prototipo NutriVision (Three.js).
 *
 * Un "gemelo digital" es una réplica virtual que se comporta como el equipo
 * real: si el ESP32 mide más peso, el plato baja; si sube el gas, la fruta
 * desprende más partículas que viajan hasta el MQ-135; el LED RGB y la pantalla OLED muestran lo mismo que
 * mostrarían en el hardware.
 *
 * Todas las piezas se construyen con geometrías básicas (cajas, cilindros,
 * esferas, tubos), sin modelos externos, para que funcione sin internet.
 *
 * Funciones públicas:
 *   iniciarGemelo(contenedor)          -> crea la escena.
 *   actualizarGemelo(datos)            -> peso, gas, estado y fruta actuales.
 *   colocarFruta(fruta, manchas, estado) -> pone una fruta 3D sobre el plato
 *                                         con el aspecto de su estado.
 *   animarComando(comando)             -> tara, buzzer, probar_led, reiniciar_alerta.
 */

import * as THREE from "three";
import { OrbitControls } from "three/addons/OrbitControls.js";

// ---------------------------------------------------------------------------
// Constantes
// ---------------------------------------------------------------------------
const COLORES_ESTADO = {
  ESPERA: 0x3b82f6,
  FRESCA: 0x22c55e,
  MADURA: 0xfacc15,
  PODRIDA: 0xef4444,
};
const MAXIMO_PARTICULAS = 520;
const ALTURA_PLATO = 1.62;
// Fracción del giro completo hacia la fruta que se aplica al cabezal del
// MQ-135 (0 = vertical, 1 = apuntando de lleno a la fruta).
const FRACCION_INCLINACION_MQ135 = 0.4;

// Estado interno del gemelo (valores "objetivo" que llegan del servidor y
// valores "visibles" que se acercan suavemente para animar sin saltos).
const gemelo = {
  escena: null,
  camara: null,
  renderizador: null,
  controles: null,
  reloj: new THREE.Clock(),
  piezas: {},
  objetivo: { peso: 0, gas: 0, estado: "ESPERA", fruta: "—", voltaje: 0 },
  visible: { peso: 0, gas: 0 },
  fruta: null,
  caidaFruta: null,
  efectoLed: null,
  efectoBuzzer: null,
  efectoTara: 0,
  textoOledPrevio: "",
};

// ---------------------------------------------------------------------------
// Utilidades de materiales y etiquetas
// ---------------------------------------------------------------------------
function material(color, opciones = {}) {
  return new THREE.MeshStandardMaterial({ color, roughness: 0.6, metalness: 0.1, ...opciones });
}

function malla(geometria, mat, x = 0, y = 0, z = 0) {
  const objeto = new THREE.Mesh(geometria, mat);
  objeto.position.set(x, y, z);
  objeto.castShadow = true;
  objeto.receiveShadow = true;
  return objeto;
}

/** Etiqueta flotante (sprite con texto) para identificar cada componente. */
function crearEtiqueta(texto) {
  const lienzo = document.createElement("canvas");
  lienzo.width = 256;
  lienzo.height = 64;
  const ctx = lienzo.getContext("2d");
  ctx.fillStyle = "rgba(13,16,20,0.85)";
  ctx.strokeStyle = "rgba(163,230,53,0.7)";
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.roundRect(4, 4, 248, 56, 12);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = "#e6ebf0";
  ctx.font = "600 28px ui-monospace, Menlo, monospace";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(texto, 128, 34);
  const textura = new THREE.CanvasTexture(lienzo);
  textura.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: textura, depthTest: false, transparent: true }));
  sprite.scale.set(2.4, 0.6, 1);
  sprite.renderOrder = 10;
  return sprite;
}

/** Cable entre dos puntos (tubo curvo), como los jumpers del montaje. */
function crearCable(puntos, color) {
  const curva = new THREE.CatmullRomCurve3(puntos.map((p) => new THREE.Vector3(...p)));
  const geometria = new THREE.TubeGeometry(curva, 48, 0.045, 8, false);
  return malla(geometria, material(color, { roughness: 0.4 }));
}

// ---------------------------------------------------------------------------
// Construcción de componentes
// ---------------------------------------------------------------------------
function crearMesa() {
  const mesa = malla(new THREE.CylinderGeometry(22, 22, 0.4, 64), material(0x1a1f26, { roughness: 0.9 }), 0, -0.2, 0);
  mesa.castShadow = false;
  gemelo.escena.add(mesa);
  const rejilla = new THREE.GridHelper(40, 40, 0x2b3440, 0x1f262e);
  rejilla.position.y = 0.01;
  gemelo.escena.add(rejilla);
}

function crearBascula() {
  const grupo = new THREE.Group();

  // Base de la báscula (carcasa) con borde redondeado simulado.
  const base = malla(new THREE.BoxGeometry(9, 1.1, 7.4), material(0xd9dde2, { roughness: 0.35 }), 0, 0.55, 0);
  grupo.add(base);
  const franja = malla(new THREE.BoxGeometry(9.05, 0.12, 7.45), material(0x2a3139), 0, 0.12, 0);
  grupo.add(franja);

  // Visor frontal de la báscula.
  const visor = malla(new THREE.BoxGeometry(3.2, 0.6, 0.08), material(0x0b0f14, { roughness: 0.2 }), 0, 0.6, 3.72);
  grupo.add(visor);

  // Soporte central de la celda de carga (la barra de aluminio).
  const celda = malla(new THREE.BoxGeometry(4.5, 0.35, 0.9), material(0xb9c0c8, { metalness: 0.7, roughness: 0.3 }), 0, 1.25, 0);
  grupo.add(celda);

  // Plato de acero.
  const plato = new THREE.Group();
  const disco = malla(new THREE.CylinderGeometry(3.6, 3.45, 0.22, 64), material(0xe6e9ec, { metalness: 0.85, roughness: 0.22 }));
  const aro = malla(new THREE.TorusGeometry(3.55, 0.07, 12, 64), material(0xc8ced5, { metalness: 0.9, roughness: 0.2 }));
  aro.rotation.x = Math.PI / 2;
  aro.position.y = 0.11;
  plato.add(disco, aro);
  plato.position.y = ALTURA_PLATO - 0.11;
  grupo.add(plato);

  const etiqueta = crearEtiqueta("Celda 1 kg");
  etiqueta.position.set(0, 4.6, -3.2);
  grupo.add(etiqueta);

  gemelo.escena.add(grupo);
  gemelo.piezas.plato = plato;
  gemelo.piezas.disco = disco;
}

function crearHX711() {
  const grupo = new THREE.Group();
  const placa = malla(new THREE.BoxGeometry(2.2, 0.12, 1.4), material(0x0f6b3a, { roughness: 0.5 }));
  const chip = malla(new THREE.BoxGeometry(0.8, 0.14, 0.5), material(0x111111), 0, 0.13, 0);
  grupo.add(placa, chip);
  for (let i = 0; i < 4; i++) {
    grupo.add(malla(new THREE.CylinderGeometry(0.06, 0.06, 0.3, 8), material(0xd4a64a, { metalness: 0.8 }), -0.9 + i * 0.25, 0.15, 0.55));
  }
  grupo.position.set(-7, 0.06, 2.6);
  const etiqueta = crearEtiqueta("HX711");
  etiqueta.position.set(0, 1.4, 0);
  grupo.add(etiqueta);
  gemelo.escena.add(grupo);
}

function crearESP32() {
  const grupo = new THREE.Group();
  const placa = malla(new THREE.BoxGeometry(5.2, 0.16, 2.6), material(0x1d1f24, { roughness: 0.55 }));
  const blindaje = malla(new THREE.BoxGeometry(1.8, 0.3, 1.6), material(0xb8bec6, { metalness: 0.9, roughness: 0.25 }), 1.2, 0.22, 0);
  const antena = malla(new THREE.BoxGeometry(0.9, 0.04, 1.6), material(0x0b0c0e), 2.4, 0.1, 0);
  const usb = malla(new THREE.BoxGeometry(0.5, 0.25, 0.7), material(0x9aa1a9, { metalness: 0.8 }), -2.55, 0.18, 0);
  grupo.add(placa, blindaje, antena, usb);
  // Hileras de pines a ambos lados.
  const matPin = material(0xd4a64a, { metalness: 0.9, roughness: 0.3 });
  for (let i = 0; i < 15; i++) {
    const x = -2.1 + i * 0.3;
    grupo.add(malla(new THREE.BoxGeometry(0.1, 0.18, 0.1), matPin, x, 0.15, 1.15));
    grupo.add(malla(new THREE.BoxGeometry(0.1, 0.18, 0.1), matPin, x, 0.15, -1.15));
  }
  // LED de actividad Wi-Fi de la placa (parpadea).
  const ledPlaca = malla(new THREE.SphereGeometry(0.07, 12, 12), new THREE.MeshBasicMaterial({ color: 0x60a5fa }), -1.4, 0.14, 0.6);
  grupo.add(ledPlaca);
  grupo.position.set(8.2, 0.08, 1.6);
  const etiqueta = crearEtiqueta("ESP32");
  etiqueta.position.set(0, 1.5, 0.8);
  grupo.add(etiqueta);
  gemelo.escena.add(grupo);
  gemelo.piezas.ledPlaca = ledPlaca;
}

/** Pantalla OLED SSD1306 128x64: su imagen es un canvas que redibujamos. */
function crearOLED() {
  const grupo = new THREE.Group();
  const placa = malla(new THREE.BoxGeometry(3.4, 2.0, 0.12), material(0x1e3a8a, { roughness: 0.5 }));
  const marco = malla(new THREE.BoxGeometry(3.1, 1.6, 0.06), material(0x050505), 0, 0, 0.08);

  const lienzo = document.createElement("canvas");
  lienzo.width = 256;
  lienzo.height = 128;
  const textura = new THREE.CanvasTexture(lienzo);
  textura.colorSpace = THREE.SRGBColorSpace;
  textura.magFilter = THREE.NearestFilter;
  const pantalla = new THREE.Mesh(new THREE.PlaneGeometry(2.9, 1.45), new THREE.MeshBasicMaterial({ map: textura }));
  pantalla.position.z = 0.115;

  const soporte = malla(new THREE.BoxGeometry(0.3, 1.4, 0.3), material(0x2a3139), 0, -1.6, -0.2);
  grupo.add(placa, marco, pantalla, soporte);
  grupo.position.set(8.2, 2.4, -1.6);
  grupo.rotation.x = -0.18;
  const etiqueta = crearEtiqueta("OLED SSD1306");
  etiqueta.position.set(0, 1.6, 0);
  grupo.add(etiqueta);
  gemelo.escena.add(grupo);
  gemelo.piezas.lienzoOled = lienzo;
  gemelo.piezas.texturaOled = textura;
}

/** LED RGB de cátodo común: una cúpula con material emisivo + luz puntual. */
function crearLED() {
  const grupo = new THREE.Group();
  const matLed = new THREE.MeshStandardMaterial({
    color: COLORES_ESTADO.ESPERA, emissive: COLORES_ESTADO.ESPERA, emissiveIntensity: 1.1,
    transparent: true, opacity: 0.92, roughness: 0.15,
  });
  const cupula = malla(new THREE.SphereGeometry(0.42, 24, 24, 0, Math.PI * 2, 0, Math.PI / 2), matLed, 0, 0.55, 0);
  const cuerpo = malla(new THREE.CylinderGeometry(0.42, 0.42, 0.55, 24), matLed, 0, 0.27, 0);
  const halo = new THREE.Mesh(
    new THREE.SphereGeometry(1.1, 24, 24),
    new THREE.MeshBasicMaterial({ color: COLORES_ESTADO.ESPERA, transparent: true, opacity: 0.12, depthWrite: false }),
  );
  halo.position.y = 0.55;
  const luz = new THREE.PointLight(COLORES_ESTADO.ESPERA, 6, 9, 1.6);
  luz.position.y = 0.9;
  grupo.add(cupula, cuerpo, halo, luz);
  grupo.position.set(11.6, 0, 3.9);
  const etiqueta = crearEtiqueta("LED RGB");
  etiqueta.position.set(0, 1.7, 0);
  grupo.add(etiqueta);
  gemelo.escena.add(grupo);
  gemelo.piezas.led = { material: matLed, halo, luz };
}

/** Buzzer: cilindro negro; al probarlo emite anillos de "sonido". */
function crearBuzzer() {
  const grupo = new THREE.Group();
  grupo.add(malla(new THREE.CylinderGeometry(0.55, 0.55, 0.45, 32), material(0x121417, { roughness: 0.4 }), 0, 0.23, 0));
  grupo.add(malla(new THREE.CylinderGeometry(0.12, 0.12, 0.47, 16), material(0x3a3f45), 0, 0.24, 0));
  const anillos = [];
  for (let i = 0; i < 3; i++) {
    const anillo = new THREE.Mesh(
      new THREE.TorusGeometry(0.6, 0.03, 8, 48),
      new THREE.MeshBasicMaterial({ color: 0xa3e635, transparent: true, opacity: 0 }),
    );
    anillo.rotation.x = Math.PI / 2;
    anillo.position.y = 0.5;
    grupo.add(anillo);
    anillos.push(anillo);
  }
  grupo.position.set(11.6, 0, -0.6);
  const etiqueta = crearEtiqueta("Buzzer");
  etiqueta.position.set(0, 1.4, 0);
  grupo.add(etiqueta);
  gemelo.escena.add(grupo);
  gemelo.piezas.anillosBuzzer = anillos;
}

/**
 * Sensor MQ-135 sobre un soporte, con el cabezal INCLINADO hacia la fruta
 * (así la rejilla "mira" al plato, como en el montaje real).
 * Las partículas de gas NO salen del sensor: nacen en la superficie de la
 * fruta y viajan hasta la rejilla, que es donde el sensor las "respira".
 */
function crearMQ135() {
  const grupo = new THREE.Group();

  // Soporte: base sobre la mesa + poste vertical.
  grupo.add(malla(new THREE.CylinderGeometry(0.9, 1.0, 0.15, 32), material(0x2a3139, { roughness: 0.7 }), 0, 0.075, 0));
  grupo.add(malla(new THREE.CylinderGeometry(0.12, 0.12, 1.5, 12), material(0x9aa1a9, { metalness: 0.8, roughness: 0.3 }), 0, 0.85, 0));

  // Cabezal: placa azul del módulo + cápsula metálica + rejilla.
  const cabezal = new THREE.Group();
  cabezal.add(malla(new THREE.BoxGeometry(2.4, 0.12, 2.0), material(0x1d4ed8, { roughness: 0.5 }), 0, 0.06, 0));
  cabezal.add(malla(new THREE.CylinderGeometry(0.85, 0.85, 0.9, 32), material(0xb4bac2, { metalness: 0.85, roughness: 0.3 }), 0, 0.57, 0));
  const rejilla = malla(
    new THREE.CylinderGeometry(0.78, 0.78, 0.04, 32),
    material(0x6b7280, { metalness: 0.6, roughness: 0.6, wireframe: true }), 0, 1.04, 0,
  );
  cabezal.add(rejilla);

  // Halo que se ilumina en la rejilla cuanto más gas "respira" el sensor.
  const halo = new THREE.Mesh(
    new THREE.SphereGeometry(1.0, 24, 24),
    new THREE.MeshBasicMaterial({ color: 0xfbbf24, transparent: true, opacity: 0, depthWrite: false }),
  );
  halo.position.y = 1.05;
  cabezal.add(halo);
  cabezal.position.y = 1.6;
  grupo.add(cabezal);

  grupo.position.set(-6.4, 0, -2.4);
  const etiqueta = crearEtiqueta("MQ-135");
  etiqueta.position.set(0, 3.9, 0);
  grupo.add(etiqueta);
  gemelo.escena.add(grupo);

  // Inclinación: giramos el cabezal una FRACCIÓN del ángulo que haría falta
  // para apuntar de lleno a la fruta (inclinación leve, ~30°).
  grupo.updateMatrixWorld(true);
  const centroCabezal = cabezal.getWorldPosition(new THREE.Vector3());
  const haciaFruta = new THREE.Vector3(0, ALTURA_PLATO + 1.4, 0).sub(centroCabezal).normalize();
  const giroCompleto = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 1, 0), haciaFruta);
  cabezal.quaternion.identity().slerp(giroCompleto, FRACCION_INCLINACION_MQ135);
  grupo.updateMatrixWorld(true);

  // Partículas en coordenadas del MUNDO (viajan entre la fruta y el sensor).
  const posiciones = new Float32Array(MAXIMO_PARTICULAS * 3);
  const colores = new Float32Array(MAXIMO_PARTICULAS * 3);
  const geometria = new THREE.BufferGeometry();
  geometria.setAttribute("position", new THREE.BufferAttribute(posiciones, 3));
  geometria.setAttribute("color", new THREE.BufferAttribute(colores, 3));
  geometria.setDrawRange(0, 0);
  const particulas = new THREE.Points(geometria, new THREE.PointsMaterial({
    size: 0.18, map: crearTexturaParticula(), vertexColors: true, transparent: true,
    depthWrite: false, blending: THREE.AdditiveBlending,
  }));
  particulas.frustumCulled = false;
  gemelo.escena.add(particulas);

  gemelo.piezas.gas = {
    particulas, posiciones, colores, halo, rejilla,
    // Trayectoria de cada partícula: curva de Bézier inicio -> control -> destino.
    inicio: new Float32Array(MAXIMO_PARTICULAS * 3),
    control: new Float32Array(MAXIMO_PARTICULAS * 3),
    destino: new Float32Array(MAXIMO_PARTICULAS * 3),
    progreso: new Float32Array(MAXIMO_PARTICULAS),
    duracion: new Float32Array(MAXIMO_PARTICULAS),
    activasPrevias: 0,
  };
}

/** Punto suave y redondo para las partículas (en vez de cuadrados). */
function crearTexturaParticula() {
  const lienzo = document.createElement("canvas");
  lienzo.width = lienzo.height = 64;
  const ctx = lienzo.getContext("2d");
  const degradado = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
  degradado.addColorStop(0, "rgba(255,255,255,1)");
  degradado.addColorStop(0.4, "rgba(255,255,255,0.55)");
  degradado.addColorStop(1, "rgba(255,255,255,0)");
  ctx.fillStyle = degradado;
  ctx.fillRect(0, 0, 64, 64);
  return new THREE.CanvasTexture(lienzo);
}

/**
 * Da a la partícula `indice` una nueva trayectoria:
 *   inicio  -> un punto al azar sobre la superficie de la fruta,
 *   destino -> un punto al azar sobre la rejilla del MQ-135,
 *   control -> punto intermedio elevado: la curva sube un poco y luego
 *              entra al sensor, como una voluta de gas.
 */
function reiniciarParticula(indice, progresoInicial = 0) {
  const gas = gemelo.piezas.gas;
  const fruta = gemelo.fruta;
  if (!fruta) return;

  const { centroEmision, radiosEmision } = fruta.userData;
  const direccion = new THREE.Vector3(aleatorio(-1, 1), aleatorio(-0.2, 1), aleatorio(-1, 1)).normalize();
  const inicio = new THREE.Vector3(
    centroEmision.x + direccion.x * radiosEmision.x,
    centroEmision.y + direccion.y * radiosEmision.y,
    centroEmision.z + direccion.z * radiosEmision.z,
  );
  fruta.updateMatrixWorld(true);
  fruta.localToWorld(inicio);

  const destino = gas.rejilla.localToWorld(new THREE.Vector3(aleatorio(-0.5, 0.5), 0.05, aleatorio(-0.5, 0.5)));
  const control = inicio.clone().lerp(destino, 0.5);
  control.y += aleatorio(0.8, 2.2);
  control.x += aleatorio(-1, 1);
  control.z += aleatorio(-1, 1);

  inicio.toArray(gas.inicio, indice * 3);
  control.toArray(gas.control, indice * 3);
  destino.toArray(gas.destino, indice * 3);
  gas.progreso[indice] = progresoInicial;
  gas.duracion[indice] = aleatorio(1.8, 3.4);
}


function crearCables() {
  const cables = [
    // HX711 -> celda de carga (E+/E-/A+/A-)
    [[[-6.2, 0.2, 2.6], [-5, 0.3, 1.8], [-4.4, 0.6, 0.6]], 0xef4444],
    [[[-6.0, 0.2, 2.8], [-5, 0.25, 2.2], [-4.4, 0.4, 1.2]], 0x111111],
    // HX711 -> ESP32 (DT, SCK)
    [[[-6.4, 0.2, 3.3], [-2, 0.15, 5.2], [4, 0.15, 4.8], [6.5, 0.2, 2.8]], 0xfacc15],
    [[[-6.2, 0.2, 3.3], [-2, 0.12, 5.0], [4, 0.12, 4.6], [6.8, 0.2, 2.8]], 0x22c55e],
    // MQ-135 -> ESP32 (AO -> GPIO34)
    [[[-6, 0.15, -1.6], [-2, 0.1, -4.6], [4, 0.1, -4.2], [7.0, 0.2, 0.3]], 0x3b82f6],
    // ESP32 -> OLED (I2C)
    [[[8.0, 0.2, 0.3], [8.0, 0.6, -0.8], [8.0, 0.9, -1.4]], 0xa855f7],
    // ESP32 -> LED y buzzer
    [[[10.3, 0.2, 2.4], [11.0, 0.15, 3.2], [11.5, 0.2, 3.8]], 0xf97316],
    [[[10.3, 0.2, 0.8], [11.0, 0.15, 0.0], [11.5, 0.2, -0.4]], 0x94a3b8],
  ];
  cables.forEach(([puntos, color]) => gemelo.escena.add(crearCable(puntos, color)));
}

// ---------------------------------------------------------------------------
// Frutas 3D procedurales: su aspecto refleja el ESTADO y el % de manchas
// ---------------------------------------------------------------------------
const ANCHO_TEXTURA = 512;
const ALTO_TEXTURA = 256;

/**
 * Colores de cáscara por fruta y estado:
 *   FRESCA      -> color vivo y brillante (rugosidad baja = cáscara lisa).
 *   MADURA      -> color algo más apagado.
 *   PODRIDA -> piel oscurecida y opaca (rugosidad alta).
 * `puntas` es el color de los extremos del banano (verde cuando está fresco).
 */
const PALETAS_CASCARA = {
  Manzana: {
    FRESCA:      { base: "#cc1f2b", sombra: "#8f1018", rugosidad: 0.3 },
    MADURA:      { base: "#b3292a", sombra: "#7a1a15", rugosidad: 0.45 },
    PODRIDA: { base: "#7e3b24", sombra: "#4a2113", rugosidad: 0.85 },
  },
  Banano: {
    FRESCA:      { base: "#f6da45", sombra: "#dcbf2e", puntas: "#7fae3a", rugosidad: 0.45 },
    MADURA:      { base: "#efbf2c", sombra: "#c9971d", puntas: "#5a3a18", rugosidad: 0.55 },
    PODRIDA: { base: "#5e4120", sombra: "#2f1f0e", puntas: "#140c06", rugosidad: 0.9 },
  },
  Naranja: {
    FRESCA:      { base: "#f8951f", sombra: "#e2760a", rugosidad: 0.5 },
    MADURA:      { base: "#e3801b", sombra: "#bd600c", rugosidad: 0.6 },
    PODRIDA: { base: "#a5632b", sombra: "#6b3d18", rugosidad: 0.9 },
  },
};

/**
 * Tipo de mancha por fruta y estado: radio (px de textura) y degradado del
 * centro al borde. MADURA = pecas/manchas marrones moderadas; PODRIDA =
 * lesiones grandes marrón-negro (o moho blanco-verdoso en la naranja).
 */
const ESTILOS_MANCHA = {
  Manzana: {
    MADURA: { radio: [5, 15], paradas: [[0, "rgba(96,52,20,0.9)"], [0.7, "rgba(124,72,30,0.55)"], [1, "rgba(124,72,30,0)"]] },
    PODRIDA: { radio: [16, 46], paradas: [[0, "rgba(16,10,5,0.97)"], [0.4, "rgba(58,30,12,0.92)"], [0.75, "rgba(112,62,26,0.65)"], [1, "rgba(112,62,26,0)"]] },
  },
  Banano: {
    MADURA: { radio: [2, 6], paradas: [[0, "rgba(70,38,12,0.95)"], [0.6, "rgba(100,58,20,0.7)"], [1, "rgba(100,58,20,0)"]] },
    PODRIDA: { radio: [10, 38], paradas: [[0, "rgba(10,6,3,0.98)"], [0.55, "rgba(22,14,7,0.9)"], [1, "rgba(30,20,10,0)"]] },
  },
  Naranja: {
    MADURA: { radio: [5, 14], paradas: [[0, "rgba(110,58,18,0.85)"], [0.7, "rgba(140,80,26,0.5)"], [1, "rgba(140,80,26,0)"]] },
    PODRIDA: { radio: [14, 40], paradas: [[0, "rgba(48,28,12,0.95)"], [0.6, "rgba(96,56,22,0.75)"], [1, "rgba(96,56,22,0)"]] },
  },
};

function aleatorio(minimo, maximo) {
  return minimo + Math.random() * (maximo - minimo);
}

/** Estado válido para pintar (ESPERA u otros valores se tratan como FRESCA). */
function normalizarEstado(estado) {
  return ["FRESCA", "MADURA", "PODRIDA"].includes(estado) ? estado : "FRESCA";
}

/**
 * Qué fracción de la cáscara se pinta con manchas. Sale del % REAL de OpenCV,
 * con un mínimo por estado para que MADURA y PODRIDA siempre se noten.
 */
function calcularCobertura(estado, porcentajeManchas) {
  const fraccion = porcentajeManchas / 100;
  if (estado === "PODRIDA") return Math.min(Math.max(fraccion, 0.4), 0.95);
  if (estado === "MADURA") return Math.min(Math.max(fraccion, 0.12), 0.45);
  return Math.min(fraccion, 0.1) * 0.25; // fresca: apenas marcas naturales
}

/** Dibuja una mancha con degradado radial. Si toca el borde horizontal se
 *  repite al otro lado para que no quede cortada en la costura de la fruta. */
function dibujarMancha(ctx, x, y, radio, paradas) {
  const alargamiento = aleatorio(0.7, 1.5);
  const giro = Math.random() * Math.PI;
  for (const desplazamiento of [-ANCHO_TEXTURA, 0, ANCHO_TEXTURA]) {
    const cx = x + desplazamiento;
    if (cx + radio * 1.5 < 0 || cx - radio * 1.5 > ANCHO_TEXTURA) continue;
    const degradado = ctx.createRadialGradient(cx, y, 0, cx, y, radio);
    paradas.forEach(([posicion, color]) => degradado.addColorStop(posicion, color));
    ctx.fillStyle = degradado;
    ctx.beginPath();
    ctx.ellipse(cx, y, radio * alargamiento, radio, giro, 0, Math.PI * 2);
    ctx.fill();
  }
}

/** Pinta manchas al azar hasta cubrir aproximadamente la fracción pedida. */
function salpicarManchas(ctx, cobertura, estilo, margenVertical) {
  const altoUtil = ALTO_TEXTURA - 2 * margenVertical;
  const areaObjetivo = cobertura * ANCHO_TEXTURA * altoUtil;
  let areaPintada = 0;
  for (let intento = 0; areaPintada < areaObjetivo && intento < 5000; intento++) {
    const radio = aleatorio(...estilo.radio);
    dibujarMancha(ctx, Math.random() * ANCHO_TEXTURA, margenVertical + Math.random() * altoUtil, radio, estilo.paradas);
    // Factor 0,6: el borde del degradado es transparente y las manchas se solapan.
    areaPintada += Math.PI * radio * radio * 0.6;
  }
}

// % de moho de la fruta que se está construyendo (lo fija colocarFruta).
let porcentajeMohoActual = 0;

/** Moho de fruta podrida: colonias blanco-verdosas y algodonosas. */
function dibujarMoho(ctx, cantidadColonias) {
  for (let c = 0; c < cantidadColonias; c++) {
    const x = Math.random() * ANCHO_TEXTURA;
    const y = aleatorio(40, ALTO_TEXTURA - 40);
    const radio = aleatorio(14, 34);
    dibujarMancha(ctx, x, y, radio * 0.7, [[0, "rgba(96,140,92,0.85)"], [1, "rgba(96,140,92,0)"]]);
    for (let p = 0; p < 160; p++) {
      const angulo = Math.random() * Math.PI * 2;
      const distancia = Math.sqrt(Math.random()) * radio;
      ctx.fillStyle = `rgba(240,242,228,${aleatorio(0.35, 0.8)})`;
      ctx.beginPath();
      ctx.arc(x + Math.cos(angulo) * distancia, y + Math.sin(angulo) * distancia, aleatorio(0.8, 2.4), 0, Math.PI * 2);
      ctx.fill();
    }
  }
}

/** Arrugas: líneas oscuras finas y onduladas (piel deshidratada). */
function dibujarArrugas(ctx, cantidad, color) {
  ctx.strokeStyle = color;
  for (let i = 0; i < cantidad; i++) {
    ctx.lineWidth = aleatorio(0.8, 2.2);
    ctx.beginPath();
    let x = Math.random() * ANCHO_TEXTURA;
    let y = aleatorio(30, ALTO_TEXTURA - 30);
    ctx.moveTo(x, y);
    for (let tramo = 0; tramo < 6; tramo++) {
      x += aleatorio(-14, 14);
      y += aleatorio(6, 16);
      ctx.lineTo(x, y);
    }
    ctx.stroke();
  }
}

/**
 * Textura de cáscara de 512x256. En las frutas redondas, el eje X del lienzo
 * da la vuelta a la fruta y el eje Y va de arriba a abajo. En el banano, X
 * recorre el largo del banano e Y la vuelta alrededor.
 */
function crearTexturaCascara(fruta, estado, porcentajeManchas) {
  const paleta = PALETAS_CASCARA[fruta][estado];
  const lienzo = document.createElement("canvas");
  lienzo.width = ANCHO_TEXTURA;
  lienzo.height = ALTO_TEXTURA;
  const ctx = lienzo.getContext("2d");

  const esBanano = fruta === "Banano";
  // Más oscuro en los bordes del lienzo: polos de la manzana/naranja o
  // aristas laterales del banano.
  const degradado = ctx.createLinearGradient(0, 0, 0, ALTO_TEXTURA);
  degradado.addColorStop(0, paleta.sombra);
  degradado.addColorStop(0.5, paleta.base);
  degradado.addColorStop(1, paleta.sombra);
  ctx.fillStyle = degradado;
  ctx.fillRect(0, 0, ANCHO_TEXTURA, ALTO_TEXTURA);

  // Vetas finas y poros para que no parezca plástico.
  for (let i = 0; i < 260; i++) {
    ctx.fillStyle = `rgba(255,255,255,${Math.random() * (estado === "FRESCA" ? 0.08 : 0.03)})`;
    ctx.fillRect(Math.random() * ANCHO_TEXTURA, Math.random() * ALTO_TEXTURA, 1 + Math.random() * 3, 6 + Math.random() * 20);
  }
  if (fruta === "Naranja") {
    for (let i = 0; i < 2600; i++) {
      ctx.fillStyle = `rgba(120,60,0,${aleatorio(0.1, 0.24)})`;
      ctx.beginPath();
      ctx.arc(Math.random() * ANCHO_TEXTURA, Math.random() * ALTO_TEXTURA, aleatorio(0.8, 2), 0, Math.PI * 2);
      ctx.fill();
    }
  }
  if (fruta === "Manzana" && estado === "FRESCA") {
    // Lenticelas: puntitos claros típicos de una manzana sana.
    for (let i = 0; i < 180; i++) {
      ctx.fillStyle = `rgba(255,226,150,${aleatorio(0.25, 0.55)})`;
      ctx.beginPath();
      ctx.arc(Math.random() * ANCHO_TEXTURA, aleatorio(20, ALTO_TEXTURA - 20), aleatorio(0.6, 1.6), 0, Math.PI * 2);
      ctx.fill();
    }
  }
  if (esBanano) {
    // Puntas del banano: verdes si está fresco, marrón/negro si no.
    for (const [x0, x1] of [[0, 60], [ANCHO_TEXTURA, ANCHO_TEXTURA - 60]]) {
      const punta = ctx.createLinearGradient(x0, 0, x1, 0);
      punta.addColorStop(0, paleta.puntas);
      punta.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = punta;
      ctx.fillRect(Math.min(x0, x1), 0, 60, ALTO_TEXTURA);
    }
    if (estado === "PODRIDA") {
      // Restos de amarillo opaco bajo las manchas negras.
      salpicarManchas(ctx, 0.12, { radio: [10, 26], paradas: [[0, "rgba(176,132,44,0.55)"], [1, "rgba(176,132,44,0)"]] }, 0);
    }
  }

  // Manchas proporcionales al % real medido por OpenCV.
  const estilo = ESTILOS_MANCHA[fruta][estado];
  const cobertura = calcularCobertura(estado, porcentajeManchas);
  const margenVertical = esBanano ? 0 : 22;
  if (estilo) {
    salpicarManchas(ctx, cobertura, estilo, margenVertical);
  } else if (cobertura > 0) {
    salpicarManchas(ctx, cobertura, { radio: [1.5, 4], paradas: [[0, "rgba(110,70,30,0.6)"], [1, "rgba(110,70,30,0)"]] }, margenVertical);
  }
  // Moho proporcional al % REAL que midió OpenCV (en cualquier fruta).
  if (porcentajeMohoActual > 0) dibujarMoho(ctx, Math.round(2 + porcentajeMohoActual / 4));
  if (estado === "PODRIDA") {
    if (fruta === "Naranja" && porcentajeMohoActual === 0) dibujarMoho(ctx, Math.round(3 + cobertura * 8));
    if (fruta === "Manzana") dibujarArrugas(ctx, 40, "rgba(40,20,8,0.45)");
    if (esBanano) dibujarArrugas(ctx, 25, "rgba(5,3,1,0.6)");
  }

  const textura = new THREE.CanvasTexture(lienzo);
  textura.colorSpace = THREE.SRGBColorSpace;
  textura.wrapS = THREE.RepeatWrapping;
  textura.wrapT = THREE.RepeatWrapping;
  return textura;
}

/**
 * Deforma la superficie con ondulaciones suaves (piel arrugada o hundida).
 * El desplazamiento depende solo de la POSICIÓN del vértice, así los vértices
 * repetidos en la costura se mueven igual y no se abren grietas.
 */
function arrugarGeometria(geometria, amplitud) {
  if (amplitud <= 0) return geometria;
  const posicion = geometria.attributes.position;
  const normal = geometria.attributes.normal;
  const vertice = new THREE.Vector3();
  const direccion = new THREE.Vector3();
  for (let i = 0; i < posicion.count; i++) {
    vertice.fromBufferAttribute(posicion, i);
    direccion.fromBufferAttribute(normal, i);
    const ruido = Math.sin(vertice.x * 5.1 + vertice.y * 2.3) * Math.sin(vertice.z * 4.7 - vertice.y * 3.1)
      + 0.5 * Math.sin(vertice.x * 11.3 + vertice.z * 9.7);
    vertice.addScaledVector(direccion, ruido * amplitud);
    posicion.setXYZ(i, vertice.x, vertice.y, vertice.z);
  }
  geometria.computeVertexNormals();
  return geometria;
}

const AMPLITUD_ARRUGAS = { FRESCA: 0, MADURA: 0.012, PODRIDA: 0.06 };

function materialCascara(textura, paleta, estado) {
  const opciones = { map: textura, roughness: paleta.rugosidad };
  if (estado !== "FRESCA") Object.assign(opciones, { bumpMap: textura, bumpScale: estado === "PODRIDA" ? 0.05 : 0.02 });
  return material(0xffffff, opciones);
}

function crearManzana(porcentajeManchas, estado) {
  const grupo = new THREE.Group();
  // Perfil de manzana girado alrededor del eje Y (LatheGeometry).
  const perfil = [];
  for (let i = 0; i <= 24; i++) {
    const t = i / 24;
    const angulo = t * Math.PI;
    const radio = Math.sin(angulo) * (1.55 + 0.18 * Math.sin(angulo * 2)) * (1 - 0.12 * Math.pow(1 - t, 6));
    const altura = -Math.cos(angulo) * 1.35 - 0.12 * Math.sin(angulo * 3) * (t > 0.85 ? 1 : 0);
    perfil.push(new THREE.Vector2(Math.max(radio, 0.02), altura));
  }
  const geometria = arrugarGeometria(new THREE.LatheGeometry(perfil, 64), AMPLITUD_ARRUGAS[estado]);
  const textura = crearTexturaCascara("Manzana", estado, porcentajeManchas);
  const cuerpo = malla(geometria, materialCascara(textura, PALETAS_CASCARA.Manzana[estado], estado));
  if (estado === "PODRIDA") cuerpo.scale.set(0.96, 0.9, 0.96); // se deshidrata y "se hunde"
  const tallo = malla(new THREE.CylinderGeometry(0.06, 0.08, 0.7, 8), material(0x5b3a1e), 0.05, 1.55, 0);
  tallo.rotation.z = -0.2;
  grupo.add(cuerpo, tallo);
  if (estado !== "PODRIDA") {
    const hoja = malla(new THREE.SphereGeometry(0.35, 12, 8), material(estado === "FRESCA" ? 0x3f8f2f : 0x7a7a2a), 0.4, 1.7, 0);
    hoja.scale.set(1, 0.15, 0.5);
    hoja.rotation.z = 0.4;
    grupo.add(hoja);
  }
  grupo.userData.alturaBase = estado === "PODRIDA" ? 1.24 : 1.38;
  grupo.userData.centroEmision = new THREE.Vector3(0, 0, 0);
  grupo.userData.radiosEmision = new THREE.Vector3(1.5, 1.3, 1.5);
  return grupo;
}

function crearNaranja(porcentajeManchas, estado) {
  const textura = crearTexturaCascara("Naranja", estado, porcentajeManchas);
  const grupo = new THREE.Group();
  const geometria = arrugarGeometria(new THREE.SphereGeometry(1.55, 64, 40), AMPLITUD_ARRUGAS[estado]);
  const paleta = PALETAS_CASCARA.Naranja[estado];
  const cuerpo = malla(geometria, material(0xffffff, {
    map: textura, bumpMap: textura, bumpScale: estado === "PODRIDA" ? 0.06 : 0.02, roughness: paleta.rugosidad,
  }));
  cuerpo.scale.set(1, estado === "PODRIDA" ? 0.86 : 0.94, 1);
  const pezon = malla(new THREE.CylinderGeometry(0.1, 0.14, 0.12, 10), material(estado === "FRESCA" ? 0x4d7c0f : 0x4a3a1a), 0, 1.4, 0);
  grupo.add(cuerpo, pezon);
  grupo.userData.alturaBase = estado === "PODRIDA" ? 1.34 : 1.46;
  grupo.userData.centroEmision = new THREE.Vector3(0, 0, 0);
  grupo.userData.radiosEmision = new THREE.Vector3(1.55, 1.4, 1.55);
  return grupo;
}

function crearBanano(porcentajeManchas, estado) {
  // Curva del banano y tubo que se afina en las puntas.
  const curva = new THREE.CatmullRomCurve3([
    new THREE.Vector3(-2.6, 1.1, 0),
    new THREE.Vector3(-1.3, 0.25, 0.1),
    new THREE.Vector3(0.2, 0.0, 0.1),
    new THREE.Vector3(1.6, 0.35, 0),
    new THREE.Vector3(2.6, 1.15, -0.1),
  ]);
  const geometria = new THREE.TubeGeometry(curva, 80, 0.62, 6, false);
  const posicion = geometria.attributes.position;
  const uv = geometria.attributes.uv;
  const punto = new THREE.Vector3();
  const vertice = new THREE.Vector3();
  // Un banano muy pasado está blando: se aplana un poco contra el plato.
  const aplastado = estado === "PODRIDA" ? 0.82 : 1;
  for (let i = 0; i < posicion.count; i++) {
    const t = uv.getX(i);
    curva.getPointAt(Math.min(t, 1), punto);
    const afinado = Math.pow(Math.sin(Math.PI * Math.min(Math.max(t, 0.02), 0.98)), 0.55);
    vertice.fromBufferAttribute(posicion, i).sub(punto).multiplyScalar(afinado);
    vertice.y *= aplastado;
    vertice.add(punto);
    posicion.setXYZ(i, vertice.x, vertice.y, vertice.z);
  }
  geometria.computeVertexNormals();

  // UV del tubo: u recorre el largo (X del lienzo) y v la vuelta (Y del lienzo).
  // Por eso la textura se usa SIN rotar.
  const textura = crearTexturaCascara("Banano", estado, porcentajeManchas);
  const grupo = new THREE.Group();
  grupo.add(malla(geometria, materialCascara(textura, PALETAS_CASCARA.Banano[estado], estado)));
  const colorPunta = { FRESCA: 0x4a6b1f, MADURA: 0x3b2a1a, PODRIDA: 0x120a05 }[estado];
  const punta = malla(new THREE.CylinderGeometry(0.1, 0.16, 0.5, 8), material(colorPunta), 2.75, 1.4, -0.1);
  punta.rotation.z = -0.7;
  grupo.add(punta);
  grupo.userData.alturaBase = estado === "PODRIDA" ? 0.52 : 0.62;
  grupo.userData.centroEmision = new THREE.Vector3(0, 0.45, 0);
  grupo.userData.radiosEmision = new THREE.Vector3(2.3, 0.55, 0.6);
  return grupo;
}

// ---------------------------------------------------------------------------
// Pantalla OLED: dibujo del texto (igual que el firmware)
// ---------------------------------------------------------------------------
function dibujarOLED() {
  const { peso, gas, estado, fruta } = gemelo.objetivo;
  const texto = `${fruta}|${peso.toFixed(1)}|${gas}|${estado}`;
  if (texto === gemelo.textoOledPrevio) return;
  gemelo.textoOledPrevio = texto;

  const ctx = gemelo.piezas.lienzoOled.getContext("2d");
  ctx.fillStyle = "#000";
  ctx.fillRect(0, 0, 256, 128);
  ctx.fillStyle = "#7dd3fc";
  ctx.font = "bold 18px ui-monospace, Menlo, monospace";
  ctx.textBaseline = "top";
  ctx.fillText("NutriVision", 8, 6);
  ctx.fillRect(8, 28, 240, 2);

  ctx.fillStyle = "#e0f2fe";
  ctx.font = "16px ui-monospace, Menlo, monospace";
  if (estado === "ESPERA" || estado === "TARA APLICADA") {
    ctx.fillText(estado === "ESPERA" ? "Coloque una fruta" : "Tara aplicada", 8, 44);
    ctx.fillText(`Peso: ${peso.toFixed(1)} g`, 8, 68);
    ctx.fillText(`Gas : ${gas}`, 8, 92);
  } else {
    ctx.fillText(`Fruta: ${fruta}`, 8, 38);
    ctx.fillText(`Peso : ${peso.toFixed(1)} g`, 8, 58);
    ctx.fillText(`Gas  : ${gas}`, 8, 78);
    ctx.fillStyle = "#fff";
    ctx.fillRect(8, 100, 240, 22);
    ctx.fillStyle = "#000";
    ctx.font = "bold 16px ui-monospace, Menlo, monospace";
    ctx.fillText(estado, 14, 103);
  }
  gemelo.piezas.texturaOled.needsUpdate = true;
}

// ---------------------------------------------------------------------------
// Animación por cuadro
// ---------------------------------------------------------------------------
function aplicarColorLed(colorHex, intensidad = 1) {
  const { material: matLed, halo, luz } = gemelo.piezas.led;
  matLed.color.setHex(colorHex);
  matLed.emissive.setHex(colorHex);
  matLed.emissiveIntensity = 1.1 * intensidad;
  halo.material.color.setHex(colorHex);
  halo.material.opacity = 0.12 * intensidad;
  luz.color.setHex(colorHex);
  luz.intensity = 6 * intensidad;
}

function animarLed(tiempo) {
  const efecto = gemelo.efectoLed;
  if (efecto && tiempo < efecto.fin) {
    if (efecto.tipo === "prueba") {
      // Prueba del LED: recorre rojo, verde, azul y blanco.
      const secuencia = [0xff0000, 0x00ff00, 0x0000ff, 0xffffff];
      aplicarColorLed(secuencia[Math.floor((tiempo - efecto.inicio) * 4) % 4]);
    } else {
      aplicarColorLed(0xffffff, Math.sin(tiempo * 20) > 0 ? 1 : 0.15);
    }
    return;
  }
  gemelo.efectoLed = null;
  const estado = gemelo.objetivo.estado;
  const color = COLORES_ESTADO[estado] ?? COLORES_ESTADO.ESPERA;
  // En PODRIDA el LED parpadea como alarma.
  const intensidad = estado === "PODRIDA" ? 0.55 + 0.45 * Math.abs(Math.sin(tiempo * 4)) : 1;
  aplicarColorLed(color, intensidad);
}

function animarBuzzer(tiempo) {
  const anillos = gemelo.piezas.anillosBuzzer;
  const efecto = gemelo.efectoBuzzer;
  const alarmaActiva = gemelo.objetivo.estado === "PODRIDA";
  const activo = (efecto && tiempo < efecto.fin) || alarmaActiva;
  anillos.forEach((anillo, i) => {
    if (!activo) {
      anillo.material.opacity = 0;
      return;
    }
    const fase = ((tiempo * 1.6 + i / anillos.length) % 1);
    anillo.scale.setScalar(1 + fase * 2.2);
    anillo.material.opacity = (1 - fase) * (alarmaActiva && !efecto ? 0.35 : 0.8);
  });
  if (efecto && tiempo >= efecto.fin) gemelo.efectoBuzzer = null;
}

/**
 * Partículas de gas: nacen en la fruta y viajan a la rejilla del MQ-135.
 * Cuanto mayor es gas_adc, más partículas, más rápidas, más grandes y más
 * cálido el color (verde claro -> ámbar -> rojo).
 */
function animarGas(delta) {
  const gas = gemelo.piezas.gas;
  const nivel = Math.min(gemelo.visible.gas / 4095, 1);
  // Sin fruta (o mientras cae) no hay de dónde salga gas.
  const hayFuente = gemelo.fruta && !gemelo.caidaFruta;
  const activas = hayFuente ? Math.floor(MAXIMO_PARTICULAS * Math.min(Math.max(Math.pow(nivel, 0.8), 0.06), 1)) : 0;

  // Las partículas que se activan ahora arrancan en un punto aleatorio de su
  // recorrido, para que el flujo aparezca completo y no "en oleada".
  for (let i = gas.activasPrevias; i < activas; i++) reiniciarParticula(i, Math.random());
  gas.activasPrevias = activas;
  gas.particulas.geometry.setDrawRange(0, activas);

  const color = new THREE.Color().setHSL(0.25 - nivel * 0.24, 0.9, 0.6);
  gas.halo.material.color.copy(color);
  gas.halo.material.opacity = hayFuente ? 0.05 + nivel * 0.28 : 0.02;
  gas.halo.scale.setScalar(0.7 + nivel * 0.8);
  gas.particulas.material.size = 0.14 + nivel * 0.14;

  const velocidadGlobal = 0.6 + nivel * 1.4;
  const intensidad = 0.45 + nivel * 0.55;
  const tiempo = gemelo.reloj.elapsedTime;
  for (let i = 0; i < activas; i++) {
    gas.progreso[i] += (delta * velocidadGlobal) / gas.duracion[i];
    if (gas.progreso[i] >= 1) reiniciarParticula(i, 0);
    const t = gas.progreso[i];
    const u = 1 - t;
    for (let eje = 0; eje < 3; eje++) {
      const k = i * 3 + eje;
      // Curva de Bézier cuadrática: (1-t)²·inicio + 2(1-t)t·control + t²·destino
      gas.posiciones[k] = u * u * gas.inicio[k] + 2 * u * t * gas.control[k] + t * t * gas.destino[k];
    }
    // Pequeño remolino para que parezca gas y no una línea recta.
    gas.posiciones[i * 3] += Math.sin(tiempo * 3 + i) * 0.06 * u;
    gas.posiciones[i * 3 + 2] += Math.cos(tiempo * 2.6 + i * 1.7) * 0.06 * u;

    // Aparece suave al salir de la fruta y se desvanece al entrar al sensor.
    const brillo = Math.sin(Math.PI * t) * intensidad;
    gas.colores[i * 3] = color.r * brillo;
    gas.colores[i * 3 + 1] = color.g * brillo;
    gas.colores[i * 3 + 2] = color.b * brillo;
  }
  gas.particulas.geometry.attributes.position.needsUpdate = true;
  gas.particulas.geometry.attributes.color.needsUpdate = true;
}

function animarFruta(tiempo) {
  const fruta = gemelo.fruta;
  if (!fruta) return;
  const reposo = ALTURA_PLATO + fruta.userData.alturaBase + gemelo.piezas.plato.position.y - (ALTURA_PLATO - 0.11);
  const caida = gemelo.caidaFruta;
  if (caida) {
    // Caída con rebote amortiguado.
    const t = Math.min((tiempo - caida.inicio) / 0.9, 1);
    const rebote = Math.abs(Math.cos(t * Math.PI * 2.5)) * Math.pow(1 - t, 2);
    fruta.position.y = reposo + rebote * 6;
    if (t >= 1) gemelo.caidaFruta = null;
  } else {
    fruta.position.y = reposo;
  }
}

function animar() {
  const delta = Math.min(gemelo.reloj.getDelta(), 0.05);
  const tiempo = gemelo.reloj.elapsedTime;

  // Los valores visibles se acercan suavemente a los valores objetivo.
  gemelo.visible.peso += (gemelo.objetivo.peso - gemelo.visible.peso) * Math.min(delta * 6, 1);
  gemelo.visible.gas += (gemelo.objetivo.gas - gemelo.visible.gas) * Math.min(delta * 4, 1);

  // El plato baja un poco con el peso (exagerado para que se note).
  const hundimiento = Math.min(gemelo.visible.peso / 1000, 1) * 0.18;
  gemelo.piezas.plato.position.y = ALTURA_PLATO - 0.11 - hundimiento;

  // Destello del plato al hacer tara.
  if (gemelo.efectoTara > 0) {
    gemelo.efectoTara = Math.max(0, gemelo.efectoTara - delta * 1.5);
    gemelo.piezas.disco.material.emissive.setRGB(0.35 * gemelo.efectoTara, 0.5 * gemelo.efectoTara, 0.1 * gemelo.efectoTara);
  }

  gemelo.piezas.ledPlaca.visible = Math.sin(tiempo * 6) > 0;
  animarLed(tiempo);
  animarBuzzer(tiempo);
  animarGas(delta);
  animarFruta(tiempo);
  dibujarOLED();

  gemelo.controles.update();
  gemelo.renderizador.render(gemelo.escena, gemelo.camara);
  requestAnimationFrame(animar);
}

// ---------------------------------------------------------------------------
// API pública
// ---------------------------------------------------------------------------
// [OBJETIVO 5] Gemelo digital 3D: réplica virtual de la báscula (Three.js).
export function iniciarGemelo(contenedor) {
  const ancho = contenedor.clientWidth;
  const alto = contenedor.clientHeight;

  gemelo.escena = new THREE.Scene();
  gemelo.escena.fog = new THREE.Fog(0x0f1318, 30, 60);

  gemelo.camara = new THREE.PerspectiveCamera(40, ancho / alto, 0.1, 200);
  gemelo.camara.position.set(3, 12.5, 17.5);

  gemelo.renderizador = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  gemelo.renderizador.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  gemelo.renderizador.setSize(ancho, alto);
  gemelo.renderizador.shadowMap.enabled = true;
  gemelo.renderizador.shadowMap.type = THREE.PCFSoftShadowMap;
  gemelo.renderizador.toneMapping = THREE.ACESFilmicToneMapping;
  contenedor.appendChild(gemelo.renderizador.domElement);

  gemelo.controles = new OrbitControls(gemelo.camara, gemelo.renderizador.domElement);
  gemelo.controles.target.set(2, 1.2, 0);
  gemelo.controles.enableDamping = true;
  gemelo.controles.minDistance = 8;
  gemelo.controles.maxDistance = 42;
  gemelo.controles.maxPolarAngle = Math.PI * 0.47;

  // Iluminación: ambiente suave + luz principal con sombras + luz de contorno.
  gemelo.escena.add(new THREE.HemisphereLight(0xdbeafe, 0x1a1f26, 0.9));
  const luzPrincipal = new THREE.DirectionalLight(0xffffff, 2.2);
  luzPrincipal.position.set(8, 18, 10);
  luzPrincipal.castShadow = true;
  luzPrincipal.shadow.mapSize.set(2048, 2048);
  Object.assign(luzPrincipal.shadow.camera, { left: -18, right: 18, top: 18, bottom: -18 });
  gemelo.escena.add(luzPrincipal);
  const luzContorno = new THREE.DirectionalLight(0x93c5fd, 0.8);
  luzContorno.position.set(-12, 8, -10);
  gemelo.escena.add(luzContorno);

  crearMesa();
  crearBascula();
  crearHX711();
  crearESP32();
  crearOLED();
  crearLED();
  crearBuzzer();
  crearMQ135();
  crearCables();

  // Ajustar al cambiar el tamaño de la ventana.
  new ResizeObserver(() => {
    const w = contenedor.clientWidth;
    const h = contenedor.clientHeight;
    if (!w || !h) return;
    gemelo.camara.aspect = w / h;
    gemelo.camara.updateProjectionMatrix();
    gemelo.renderizador.setSize(w, h);
  }).observe(contenedor);

  animar();
}

/** Recibe la lectura actual del servidor y la refleja en el gemelo. */
// [OBJETIVO 5] El gemelo refleja el peso, el gas y el estado reales del ESP32.
export function actualizarGemelo({ peso = 0, gas = 0, estado = "ESPERA", fruta = "—" }) {
  gemelo.objetivo.peso = Math.max(0, Number(peso) || 0);
  gemelo.objetivo.gas = Math.max(0, Number(gas) || 0);
  gemelo.objetivo.estado = estado;
  gemelo.objetivo.fruta = fruta;
}

/**
 * Quita la fruta anterior y deja caer una nueva sobre el plato.
 * `estado` (FRESCA / MADURA / PODRIDA) define el aspecto de la cáscara y
 * `porcentajeManchas` (medido por OpenCV) cuánta superficie se ve manchada.
 */
export function colocarFruta(tipoFruta, porcentajeManchas = 0, estado = "FRESCA", porcentajeMoho = 0) {
  porcentajeMohoActual = Number(porcentajeMoho) || 0;
  if (gemelo.fruta) {
    gemelo.escena.remove(gemelo.fruta);
    gemelo.fruta.traverse((objeto) => {
      if (objeto.isMesh) {
        objeto.geometry.dispose();
        objeto.material.map?.dispose();
        objeto.material.dispose();
      }
    });
    gemelo.fruta = null;
  }
  const constructores = { Manzana: crearManzana, Banano: crearBanano, Naranja: crearNaranja };
  const constructor = constructores[tipoFruta];
  if (!constructor) return;

  const fruta = constructor(Number(porcentajeManchas) || 0, normalizarEstado(estado));
  fruta.rotation.y = Math.random() * Math.PI * 2;
  fruta.position.set(0, 10, 0);
  gemelo.escena.add(fruta);
  gemelo.fruta = fruta;
  gemelo.caidaFruta = { inicio: gemelo.reloj.elapsedTime };
  // Las trayectorias del gas se recalculan cuando la fruta ya está en el plato.
  gemelo.piezas.gas.activasPrevias = 0;
}

/** Efecto visual de cada comando remoto. */
export function animarComando(comando) {
  const tiempo = gemelo.reloj.elapsedTime;
  if (comando === "tara" || comando === "quitar_tara") gemelo.efectoTara = 1;
  if (comando === "buzzer") gemelo.efectoBuzzer = { fin: tiempo + 1.6 };
  if (comando === "probar_led") gemelo.efectoLed = { tipo: "prueba", inicio: tiempo, fin: tiempo + 2 };
  if (comando === "reiniciar_alerta") gemelo.efectoLed = { tipo: "reinicio", inicio: tiempo, fin: tiempo + 1 };
}
