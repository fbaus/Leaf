// Durante il trascinamento di una banana ricevuta con codice progetto (Albero e Gantt): si
// illumina il progetto con lo stesso codice e si disabilitano gli alberi con un codice
// diverso; quelli senza codice restano com'erano. Stessa regola imposta da move_task in app.py.
import { state } from "./state.js";
import { byId } from "./utils.js";

let carriedCodes = new Set();

// `ids`: il nodo trascinato e i suoi discendenti — un ramo personale può contenere banane
export function startCodeDrag(ids) {
  const tasksById = byId(state.tasks);
  const dragged = new Set(ids);
  carriedCodes = new Set(ids.map((id) => tasksById[id]?.carried_project_code).filter(Boolean));
  if (carriedCodes.size === 0) return;

  document.querySelectorAll("[data-drop-node-id]").forEach((row) => {
    const node = tasksById[row.dataset.dropNodeId];
    if (!node || dragged.has(node.id)) return;
    if (!codeAllowsDrop(node)) {
      row.classList.add("drop-disabled");
      return;
    }
    // il progetto è la radice ⭐ o la delega ufficiale 🎖️, non un'altra banana sciolta
    const isRoot = node.parent_id === null || !tasksById[node.parent_id];
    if (isRoot && node.effective_project_code && node.ticket_owner_id == null) {
      row.classList.add("drop-suggested");
    }
  });
}

export function endCodeDrag() {
  carriedCodes = new Set();
  document.querySelectorAll(".drop-disabled, .drop-suggested").forEach((row) => {
    row.classList.remove("drop-disabled", "drop-suggested");
  });
}

export function codeAllowsDrop(node) {
  const code = node.effective_project_code;
  return !code || [...carriedCodes].every((c) => c === code);
}
