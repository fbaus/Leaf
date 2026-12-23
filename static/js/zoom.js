// Zoom dell'interfaccia (Impostazioni): CSS `zoom` su <html>, preferenza per-browser come il
// tema. Il valore salvato è applicato già dallo script inline in <head> di index.html.
//
// Con lo zoom attivo il browser usa due unità diverse: getBoundingClientRect() e
// clientX/clientY sono in pixel dello schermo, mentre style.left/width, clientWidth,
// scrollLeft ecc. sono in pixel "locali" (prima dello zoom). Chi mescola le due cose deve
// passare da localRect/pointerX/pointerY, che riportano tutto ai pixel locali.
const ZOOM_KEY = "leaf-zoom";
export const ZOOM_MIN = 70;
export const ZOOM_MAX = 150;
export const ZOOM_STEP = 10;

// percentuale intera, 100 = nessuno zoom
export function currentZoom() {
  const value = Number(document.documentElement.style.getPropertyValue("--zoom"));
  return value ? Math.round(value * 100) : 100;
}

export function applyZoom(percent) {
  const clamped = Math.min(Math.max(percent, ZOOM_MIN), ZOOM_MAX);
  // --zoom serve anche al CSS: vh/vw non tengono conto dello zoom (vedi style.css)
  document.documentElement.style.setProperty("--zoom", clamped / 100);
  try {
    localStorage.setItem(ZOOM_KEY, clamped);
  } catch (e) {
    /* preferenza non salvata, ma applicata finché la pagina è aperta */
  }
}

export const zoomFactor = () => currentZoom() / 100;

export const pointerX = (event) => event.clientX / zoomFactor();
export const pointerY = (event) => event.clientY / zoomFactor();
export const viewportWidth = () => window.innerWidth / zoomFactor();
export const viewportHeight = () => window.innerHeight / zoomFactor();

export function localRect(element) {
  const r = element.getBoundingClientRect();
  const f = zoomFactor();
  return new DOMRect(r.x / f, r.y / f, r.width / f, r.height / f);
}
