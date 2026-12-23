import { state } from "./state.js";
import { STATUS_GROUPS, SORT_LABELS } from "./utils.js";

// Preferenze ricordate per utente (filtri di Foglie, progetti spuntati, opzioni dell'Albero):
// in localStorage come il tema, ma con l'id utente nella chiave, così due account sullo
// stesso browser non si mescolano. Niente sul server: su un altro PC si riparte dai default.
const prefsKey = () => `leaf-prefs-${state.currentUser.id}`;

export const TREE_SORTS = ["created", "status", "deadline"];

let lastSaved = null;

// da chiamare appena noto l'utente, prima del primo render
export function loadUserPrefs() {
  let prefs = null;
  try {
    lastSaved = localStorage.getItem(prefsKey());
    prefs = JSON.parse(lastSaved);
  } catch (e) {
    /* localStorage non disponibile o valore illeggibile: restano i default */
  }
  if (!prefs) return;
  const filters = state.leafFilters;
  if (prefs.statusGroup in STATUS_GROUPS) filters.statusGroup = prefs.statusGroup;
  if (prefs.sortBy in SORT_LABELS) filters.sortBy = prefs.sortBy;
  if (["execution_date", "deadline"].includes(prefs.dateSecondarySort)) {
    filters.dateSecondarySort = prefs.dateSecondarySort;
  }
  if (Array.isArray(prefs.rootIds) && Array.isArray(prefs.knownRootIds)) {
    filters.rootIds = new Set(prefs.rootIds);
    filters.knownRootIds = new Set(prefs.knownRootIds);
  }
  if (TREE_SORTS.includes(prefs.treeSort)) state.treeSort = prefs.treeSort;
  if (typeof prefs.treeShowClosed === "boolean") state.treeShowClosed = prefs.treeShowClosed;
}

// chiamata a ogni render: qualunque gesto cambi un filtro finisce lì, senza doverlo
// ricordare in ogni gestore
export function saveUserPrefs() {
  if (!state.currentUser) return;
  const { statusGroup, sortBy, dateSecondarySort, rootIds, knownRootIds } = state.leafFilters;
  const serialized = JSON.stringify({
    statusGroup,
    sortBy,
    dateSecondarySort,
    rootIds: rootIds && [...rootIds],
    knownRootIds: knownRootIds && [...knownRootIds],
    treeSort: state.treeSort,
    treeShowClosed: state.treeShowClosed,
  });
  if (serialized === lastSaved) return;
  lastSaved = serialized;
  try {
    localStorage.setItem(prefsKey(), serialized);
  } catch (e) {
    /* non salvate: valgono finché la pagina è aperta */
  }
}
