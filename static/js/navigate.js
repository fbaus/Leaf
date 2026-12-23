import { state, rerender, USER_ROOT_KEY } from "./state.js";
import { fetchAncestors } from "./api.js";

// una banana solitaria non ha un posto nell'Albero di chi l'ha lanciata: si apre la vista
// BANANE, con la sua riga evidenziata e le sue note nel pannello laterale
export function jumpToTicket(nodeId) {
  state.currentView = "ticket";
  state.selectedNoteNodeId = nodeId;
  state.scrollToNodeId = nodeId;
  rerender();
}

// apre la vista ALBERO (se non già attiva), espande gli antenati del nodo e lo evidenzia
export async function jumpToTree(nodeId) {
  const ancestorIds = await fetchAncestors(nodeId);
  ancestorIds.forEach((id) => state.expandedIds.add(id));
  state.expandedIds.add(USER_ROOT_KEY);
  state.currentView = "albero";
  state.scrollToNodeId = nodeId;
  rerender();
}
