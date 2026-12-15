// Refresh automatico dei dati a ogni clic sulla pagina: così si vedono le modifiche fatte
// dai colleghi (deleghe, banane, cambi di stato...) senza ricaricare la pagina a mano.
// Ricarica solo i dati (reload/reloadWorkload), mai la pagina intera: espansione
// dell'albero, filtri, scroll e note selezionate restano come sono.
//
// Non scatta quando ridisegnare farebbe perdere qualcosa all'utente: un modale/dialog/menu
// aperto, una nota in modifica, un campo di testo o una tendina in uso. Al massimo una
// volta ogni MIN_INTERVAL_MS, per non chiamare il server a ogni clic.
import { state, reload, reloadWorkload } from "./state.js";

const MIN_INTERVAL_MS = 5000;

const OVERLAY_IDS = [
  "modal-overlay",
  "settings-overlay",
  "help-overlay",
  "login-overlay",
  "dependency-picker-overlay",
  "gantt-overlay",
];

let lastRefreshAt = 0;

function isBlocked() {
  if (!state.currentUser) return true;
  if (OVERLAY_IDS.some((id) => {
    const el = document.getElementById(id);
    return el && !el.classList.contains("hidden");
  })) return true;
  // dialog di conferma, modale "nuova nota", anteprima link note, menu tasto destro
  if (document.querySelector(".confirm-overlay, .context-menu")) return true;
  // una nota in modifica inline verrebbe ridisegnata dal testo salvato, perdendo le modifiche
  if (state.editingNoteRowIds.size > 0) return true;
  // un ridisegno chiuderebbe la tendina aperta o toglierebbe il cursore dal campo
  const active = document.activeElement;
  if (active && active.matches("input, textarea, select, [contenteditable='true']")) return true;
  return false;
}

function onClick(e) {
  // il secondo clic di un doppio clic (apre la Configurazione) non deve ridisegnare in mezzo
  if (e.detail > 1) return;
  if (e.target.closest("input, textarea, select, label")) return;
  const now = Date.now();
  if (now - lastRefreshAt < MIN_INTERVAL_MS) return;
  // dopo i gestori del clic (bubbling su document): se il clic ha appena aperto un modale,
  // isBlocked() lo vede già e non si ricarica nulla
  if (isBlocked()) return;
  lastRefreshAt = now;
  const shouldApply = () => !isBlocked();
  const refresh = state.currentView === "carico" ? reloadWorkload : reload;
  // in background: un errore (rete, sessione scaduta) non deve disturbare, ci penserà la
  // prossima azione esplicita dell'utente a mostrarlo
  refresh({ shouldApply }).catch(() => {});
}

export function initAutoRefresh() {
  document.addEventListener("click", onClick);
}
