import { state, rerender, USER_ROOT_KEY } from "./state.js";
import { fetchAncestors } from "./api.js";

// Le due funzioni seguenti cambiano solo lo stato: il rerender spetta a chi chiama.

// apre la chat di un nodo nel pannello Messaggi. listRootId: il ramo al cui elenco di chat
// si potrà tornare con la freccia
export function openChat(nodeId, listRootId = null) {
  state.selectedNodeId = nodeId;
  state.chatOpen = true;
  state.chatListRootId = listRootId;
}

// clic su un nodo: di un ramo si vede l'elenco delle chat del sottoalbero, di una foglia
// direttamente la chat
export function selectNode(nodeId) {
  const isBranch = state.tasks.some((t) => t.parent_id === nodeId);
  openChat(nodeId, isBranch ? nodeId : null);
  state.chatOpen = !isBranch;
}

// una banana solitaria non ha un posto nell'Albero di chi l'ha lanciata: si apre la vista
// BANANE, con la sua riga evidenziata e la sua chat nel pannello laterale
export function jumpToTicket(nodeId) {
  state.currentView = "ticket";
  openChat(nodeId);
  state.scrollToNodeId = nodeId;
  rerender();
}

// apre la vista ALBERO (se non già attiva), espande gli antenati del nodo e lo evidenzia
export async function jumpToTree(nodeId) {
  const ancestorIds = await fetchAncestors(nodeId);
  ancestorIds.forEach((id) => state.expandedIds.add(id));
  state.expandedIds.add(USER_ROOT_KEY);
  state.currentView = "albero";
  state.treeRevealedId = nodeId;
  state.scrollToNodeId = nodeId;
  rerender();
}
