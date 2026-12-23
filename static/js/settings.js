import { state, rerender } from "./state.js";
import { applyZoom, currentZoom, ZOOM_MIN, ZOOM_MAX, ZOOM_STEP } from "./zoom.js";

// Le opzioni dell'Albero sono invece per utente: stanno in `state` e le salva prefs.js.
//
// Tema (e zoom, vedi zoom.js): un'unica preferenza per-browser, salvata in
// localStorage — non è un dato dell'account (niente sul server), coerente col fatto che è
// una preferenza del dispositivo/browser, non della persona che potrebbe usarne altri.
// L'applicazione VERA del tema (data-theme su <html>) avviene già, il prima possibile,
// nello script inline in <head> di index.html (per evitare un lampo col tema sbagliato
// prima che questo modulo — caricato in fondo al body — venga eseguito): qui si aggiungono
// solo l'apertura/chiusura del pannello e il cambio a caldo quando l'utente sceglie un tema.
const THEME_KEY = "leaf-theme";

const overlay = document.getElementById("settings-overlay");
const closeBtn = document.getElementById("settings-close");
const themeRadios = document.querySelectorAll('input[name="theme"]');

const zoomOutBtn = document.getElementById("zoom-out");
const zoomInBtn = document.getElementById("zoom-in");
const zoomResetBtn = document.getElementById("zoom-reset");
const zoomValue = document.getElementById("zoom-value");
const treeSortRadios = document.querySelectorAll('input[name="tree-sort"]');
const treeShowClosedRadios = document.querySelectorAll('input[name="tree-show-closed"]');

function updateZoomControls() {
  const zoom = currentZoom();
  zoomValue.textContent = `${zoom}%`;
  zoomOutBtn.disabled = zoom <= ZOOM_MIN;
  zoomInBtn.disabled = zoom >= ZOOM_MAX;
  zoomResetBtn.disabled = zoom === 100;
}

function changeZoom(percent) {
  applyZoom(percent);
  updateZoomControls();
  // larghezze trascinate a mano: valevano per lo spazio di prima
  state.sidePanelWidths = {};
  state.calendarLeftOffset = null;
  rerender();
}

function currentTheme() {
  try {
    const stored = localStorage.getItem(THEME_KEY);
    if (stored === "light" || stored === "dark") return stored;
  } catch (e) {
    /* localStorage non disponibile: resta il tema automatico */
  }
  return "auto";
}

function applyTheme(theme) {
  if (theme === "light" || theme === "dark") {
    document.documentElement.dataset.theme = theme;
  } else {
    delete document.documentElement.dataset.theme;
  }
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch (e) {
    /* preferenza non salvata in questa sessione, ma resta applicata finché la pagina è aperta */
  }
}

function openSettings() {
  const theme = currentTheme();
  themeRadios.forEach((radio) => {
    radio.checked = radio.value === theme;
  });
  updateZoomControls();
  treeSortRadios.forEach((radio) => {
    radio.checked = radio.value === state.treeSort;
  });
  treeShowClosedRadios.forEach((radio) => {
    radio.checked = (radio.value === "yes") === state.treeShowClosed;
  });
  overlay.classList.remove("hidden");
}

function closeSettings() {
  overlay.classList.add("hidden");
}

export function initSettings() {
  document.getElementById("settings-btn").addEventListener("click", openSettings);
  closeBtn.addEventListener("click", closeSettings);

  // stesso accorgimento del modale: chiude solo se mousedown e click sono entrambi partiti
  // dallo sfondo, altrimenti selezionare del testo trascinando fuori dal box lo chiuderebbe
  let mouseDownOnBackdrop = false;
  overlay.addEventListener("mousedown", (e) => {
    mouseDownOnBackdrop = e.target === overlay;
  });
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay && mouseDownOnBackdrop) closeSettings();
  });

  themeRadios.forEach((radio) => {
    radio.addEventListener("change", () => {
      if (radio.checked) applyTheme(radio.value);
    });
  });

  zoomOutBtn.addEventListener("click", () => changeZoom(currentZoom() - ZOOM_STEP));
  zoomInBtn.addEventListener("click", () => changeZoom(currentZoom() + ZOOM_STEP));
  zoomResetBtn.addEventListener("click", () => changeZoom(100));

  treeSortRadios.forEach((radio) => {
    radio.addEventListener("change", () => {
      state.treeSort = radio.value;
      rerender();
    });
  });
  treeShowClosedRadios.forEach((radio) => {
    radio.addEventListener("change", () => {
      state.treeShowClosed = radio.value === "yes";
      state.treeRevealedId = null;
      rerender();
    });
  });
}
