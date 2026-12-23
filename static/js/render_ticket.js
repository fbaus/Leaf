import { state, reload, rerender } from "./state.js";
import {
  isTicketOfMine,
  byId,
  STATUS_META,
  makeBadge,
  escapeHtml,
  delegationCellText,
  formatEstimatedDays,
  PENDING_DECISION_SYMBOL,
} from "./utils.js";
import { deleteTask } from "./api.js";
import { openEditModal } from "./modal.js";
import { renderMessagesPanel } from "./render_messages.js";
import { showContextMenu } from "./context_menu.js";
import { showConfirmDialog } from "./confirm_dialog.js";
import { jumpToTree, openChat } from "./navigate.js";
import { measureNaturalWidths, applyColumnWidths } from "./column_widths.js";

// Larghezze delle colonne: nessuna cella va a capo. Se c'è spazio in più si distribuisce fra
// tutte le colonne; se manca si troncano con "…", in quest'ordine e fino al minimo indicato,
// Collegata a, Esecutore e Titolo — poi la tabella scorre in orizzontale.
const SHRINK_ORDER = [
  { col: 3, min: 90 },
  { col: 2, min: 120 },
  { col: 0, min: 160 },
];

// tabella a schermo e larghezze naturali delle sue colonne: trascinando il divisore dei
// messaggi si ricalcolano solo le larghezze, senza ridisegnare la vista
let fitted = null;

function fitColumns(mainPanel) {
  const { table, natural } = fitted;
  const available = mainPanel.clientWidth;
  const total = natural.reduce((a, b) => a + b, 0);
  let widths;
  if (total <= available) {
    widths = natural.map((w) => Math.floor((w * available) / total));
  } else {
    widths = [...natural];
    let missing = total - available;
    SHRINK_ORDER.forEach(({ col, min }) => {
      const cut = Math.min(missing, Math.max(widths[col] - min, 0));
      widths[col] -= cut;
      missing -= cut;
    });
  }
  applyColumnWidths(table, widths);
}

let resizeObserver = null;
function watchPanelWidth(mainPanel) {
  if (resizeObserver) return;
  resizeObserver = new ResizeObserver(() => {
    if (state.currentView === "ticket" && fitted?.table.isConnected) fitColumns(mainPanel);
  });
  resizeObserver.observe(mainPanel);
}

// stesso doppio-conferma di render_tree.js (nessuna eliminazione, di ticket o altro, con un
// solo click)
async function confirmDeletion(node) {
  const name = `<strong>${escapeHtml(node.title)}</strong>`;
  const first = await showConfirmDialog(`Eliminare la banana ${name}?`);
  if (!first) return false;
  return showConfirmDialog(`Confermi in modo definitivo l'eliminazione di ${name}?`);
}

// stessa condizione di render_leaves.js/render_tree.js: il badge segnala solo le due fasi
// di attesa-decisione (accettazione, conferma completamento), non "questo è un ticket"
function ticketBadge(node, isOwner) {
  if (node.executor_user_id == null) return null;
  if (node.delegation_status !== "in_attesa" && !node.completion_pending) return null;
  const tooltip = node.completion_pending
    ? (isOwner ? "Completamento in attesa di conferma del committente" : "Completamento da confermare")
    : (isOwner ? `Delegato da: ${node.committente_username} (in attesa)` : `Delegato a: ${node.executor_username} (in attesa)`);
  return makeBadge(PENDING_DECISION_SYMBOL, tooltip, null, "delegation-badge");
}

function renderTable(mainPanel, tickets) {
  // .leaves-table (riusata da FOGLIE) fissa l'header con `top: var(--filter-bar-height,
  // 38px)`: qui non c'è nessuna barra filtri sopra la tabella, quindi senza azzerare questa
  // variabile l'header si "incollerebbe" 38px più in basso della sua posizione naturale fin
  // dal primo render, coprendo la prima riga sotto di sé
  mainPanel.style.setProperty("--filter-bar-height", "0px");

  const table = document.createElement("table");
  table.className = "leaves-table leaves-table-fit";

  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  ["Titolo", "Stato", "Esecutore", "Collegata a", "Data esecuzione", "Deadline", "Tempo stimato", "Codice progetto"].forEach((label) => {
    const th = document.createElement("th");
    th.textContent = label;
    headRow.appendChild(th);
  });
  thead.appendChild(headRow);
  table.appendChild(thead);

  const tasksById = byId(state.tasks);
  const tbody = document.createElement("tbody");
  tickets.forEach((node) => {
    const isOwner = node.owner_id === state.currentUser?.id;
    const tr = document.createElement("tr");
    tr.dataset.taskId = node.id;
    if (state.scrollToNodeId === node.id) tr.classList.add("highlight");
    else if (state.selectedNodeId === node.id) tr.classList.add("selected-row");
    tr.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      const items = [{ label: "Configurazione", onClick: () => openEditModal(node) }];
      // stessa regola di delete_task in app.py: eliminabile dal committente solo finché non è
      // (più) delegato E non è mai stato chiuso (un ticket completato resta nel log); un
      // superuser può sempre eliminare
      // ...oppure ancora in attesa di accettazione: il committente la ritira eliminandola
      const canDelete = state.currentUser?.is_superuser
        || (node.executor_user_id != null && node.delegation_status === "in_attesa")
        || (isOwner && node.executor_user_id == null && node.label !== "CHIUSO");
      if (canDelete) {
        items.push({
          label: "Elimina",
          onClick: async () => {
            const ok = await confirmDeletion(node);
            if (!ok) return;
            try {
              await deleteTask(node.id);
              await reload();
            } catch (err) {
              alert(err.message);
            }
          },
        });
      }
      showContextMenu(e.clientX, e.clientY, items);
    });

    const tdTitle = document.createElement("td");
    tdTitle.className = "leaf-title-cell";
    const titleRow = document.createElement("div");
    titleRow.className = "leaf-title-row";
    const titleText = document.createElement("span");
    titleText.className = "leaf-title-text";
    titleText.textContent = node.title;
    titleText.title = `${node.title}\nClic: leggi/scrivi i messaggi di questa banana`;
    // niente jumpToTree qui: un ticket non ha antenati visibili al committente, non c'è
    // un posto nell'Albero dove "saltare" — si apre invece il pannello Messaggi di questa vista
    titleText.onclick = () => {
      openChat(node.id);
      rerender();
    };
    titleRow.appendChild(titleText);

    const badge = ticketBadge(node, isOwner);
    if (badge) titleRow.appendChild(badge);
    tdTitle.appendChild(titleRow);
    tr.appendChild(tdTitle);

    const tdStatus = document.createElement("td");
    if (node.status) {
      const meta = STATUS_META[node.status];
      tdStatus.textContent = `${meta.symbol} ${meta.label}`;
      tdStatus.style.color = meta.color;
    } else {
      tdStatus.textContent = "—";
    }
    tr.appendChild(tdStatus);

    const tdExecutor = document.createElement("td");
    tdExecutor.textContent = delegationCellText(node, state.currentUser?.id) || "—";
    tdExecutor.title = tdExecutor.textContent;
    tr.appendChild(tdExecutor);

    // banana agganciata: il nodo del mio albero da cui l'ho lanciata, clic per saltarci
    const tdLinked = document.createElement("td");
    const linkedParent = node.parent_id != null ? tasksById[node.parent_id] : null;
    if (linkedParent) {
      const link = document.createElement("span");
      link.className = "ticket-linked-parent";
      link.textContent = linkedParent.title;
      link.title = `${linkedParent.title}\nVai al nodo nell'Albero`;
      link.onclick = () => jumpToTree(node.id);
      tdLinked.appendChild(link);
    } else {
      tdLinked.textContent = "—";
    }
    tr.appendChild(tdLinked);

    const tdExecutionDate = document.createElement("td");
    tdExecutionDate.textContent = node.execution_date || "—";
    tr.appendChild(tdExecutionDate);

    const tdDeadline = document.createElement("td");
    tdDeadline.textContent = node.deadline || "—";
    tr.appendChild(tdDeadline);

    const tdEstimated = document.createElement("td");
    tdEstimated.textContent = formatEstimatedDays(node.estimated_days);
    tr.appendChild(tdEstimated);

    const tdProjectCode = document.createElement("td");
    tdProjectCode.textContent = node.effective_project_code || "—";
    tr.appendChild(tdProjectCode);

    tbody.appendChild(tr);
  });
  table.appendChild(tbody);

  if (tickets.length === 0) {
    const empty = document.createElement("p");
    empty.className = "messages-empty";
    empty.textContent = "Nessuna banana lanciata.";
    mainPanel.appendChild(empty);
    return;
  }
  mainPanel.appendChild(table);
  fitted = { table, natural: measureNaturalWidths(table) };

  // arrivo da un'altra vista (jumpToTicket): stessa evidenziazione temporanea dell'Albero
  if (state.scrollToNodeId) {
    const el = table.querySelector(`tr[data-task-id="${state.scrollToNodeId}"]`);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      const idToClear = state.scrollToNodeId;
      setTimeout(() => {
        if (state.scrollToNodeId === idToClear) state.scrollToNodeId = null;
      }, 2000);
    }
  }
}

export function renderTicket(mainPanel, sidePanel, sideFocus) {
  const tickets = state.tasks
    .filter((t) => isTicketOfMine(t, state.currentUser?.id))
    .sort((a, b) => b.id - a.id);

  fitted = null;
  renderTable(mainPanel, tickets);
  renderMessagesPanel(sidePanel, sideFocus);
  // dopo il pannello dei messaggi, che toglie spazio alla tabella
  if (fitted) fitColumns(mainPanel);
  watchPanelWidth(mainPanel);
}
