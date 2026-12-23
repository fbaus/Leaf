import { state, reload, rerender } from "./state.js";
import {
  isLeaf,
  isLeafForViewer,
  isOpenLeaf,
  isSolitaryTicketOfMine,
  byId,
  rootTitle,
  projectCodeBadge,
  codeSuffix,
  STATUS_META,
  STATUS_GROUPS,
  matchesStatusGroup,
  sortRows,
  rootIdOf,
  SORT_LABELS,
  sortableHeader,
  makeBadge,
  childrenIndex,
  openLeafDescendants,
  delegationCellText,
  STATUS_IN_LISTA,
  PENDING_DECISION_SYMBOL,
} from "./utils.js";
import { setFocus } from "./api.js";
import { openEditModal } from "./modal.js";
import { jumpToTree, jumpToTicket } from "./navigate.js";
import { toggleDependencyHighlight } from "./deps_highlight.js";
import { renderCalendarOverlay, CHART_ROW_HEIGHT, isWorkloadChartVisible } from "./render_calendar.js";
import { showContextMenu } from "./context_menu.js";
import { measureNaturalWidths, applyColumnWidths } from "./column_widths.js";
import { localRect } from "./zoom.js";

// esclude dal filtro "Progetti" solo le banane solitarie DI CUI SONO COMMITTENTE: per me non
// sono un progetto selezionabile, non ho una posizione nell'albero da cui filtrarle (quelle
// agganciate a un mio nodo stanno dentro un mio progetto, che le filtra come sempre).
// Per l'esecutore che le riceve, invece, sono un nodo come un altro — se ancora una radice a
// sé, compaiono qui esattamente come un progetto di una foglia sola; se già incorporate in
// un suo progetto reale, è quel progetto a comparire, come per qualunque discendente
function getRootNodes(tasks) {
  const tasksById = byId(tasks);
  return tasks.filter(
    // una delega ricevuta ha per genitore un nodo del committente, che qui non è visibile:
    // per l'esecutore è una radice come le altre
    (t) => (t.parent_id === null || !tasksById[t.parent_id]) && !isSolitaryTicketOfMine(t, state.currentUser?.id, tasksById)
  );
}

function isRootIncluded(rootId) {
  return state.leafFilters.rootIds === null || state.leafFilters.rootIds.has(rootId);
}

// voce "🍌 BANANE" del filtro Progetti: raggruppa le banane solitarie di cui sono committente
// (non hanno un progetto radice mio da selezionare). Vive nello stesso state.leafFilters.rootIds
// dei progetti, come chiave non numerica
const BANANE_FILTER_KEY = "BANANE";

// voci del filtro Progetti: i progetti radice più "🍌 BANANE"
function filterEntries() {
  const entries = getRootNodes(state.tasks).map((root) => ({ key: root.id, label: root.title }));
  entries.push({ key: BANANE_FILTER_KEY, label: "🍌 BANANE" });
  return entries;
}

// la selezione dei progetti è ricordata fra una sessione e l'altra (prefs.js): un progetto
// comparso dopo averla fatta entra spuntato, altrimenti i suoi task resterebbero nascosti
// senza che l'utente l'abbia mai deciso
function includeNewRoots() {
  const filters = state.leafFilters;
  if (filters.rootIds === null) {
    filters.knownRootIds = null;
    return;
  }
  const keys = filterEntries().map((e) => e.key);
  if (filters.knownRootIds === null) {
    filters.knownRootIds = new Set(keys);
    return;
  }
  keys.filter((key) => !filters.knownRootIds.has(key)).forEach((key) => {
    filters.knownRootIds.add(key);
    filters.rootIds.add(key);
  });
}

// ordine "congelato" delle righe (elenco di id), per non far saltare di posizione una riga
// quando si posticipa/anticipa una data dal calendario: un salvataggio dal calendario
// aggiorna comunque i dati (reload() prende sempre i valori freschi), ma senza un ordine
// congelato ogni salvataggio ririordinerebbe l'intera tabella, facendo sparire la riga da
// dove la si stava guardando. Resta null finché l'utente non tocca un ordinamento/filtro
// esplicito (a quel punto è giusto ripartire da un ordine fresco), oppure preme il bottone
// di aggiornamento nella toolbar del calendario (render_calendar.js) — vive in state.js e
// non come variabile di modulo proprio perché entrambi i file devono leggerlo/azzerarlo
function applyFrozenOrder(leaves, tasksById) {
  if (state.leafFilters.frozenOrder === null) {
    const sorted = sortRows(
      leaves, tasksById, state.leafFilters.sortBy, state.leafFilters.dateSecondarySort, state.currentUser?.id
    );
    state.leafFilters.frozenOrder = sorted.map((n) => n.id);
    return sorted;
  }
  const remaining = new Map(leaves.map((n) => [n.id, n]));
  const ordered = [];
  state.leafFilters.frozenOrder.forEach((id) => {
    const n = remaining.get(id);
    if (n) {
      ordered.push(n);
      remaining.delete(id);
    }
  });
  // righe non ancora nell'ordine congelato (nuove foglie, o riapparse dopo un filtro): in
  // coda, ordinate fra loro con l'ordinamento normale
  if (remaining.size > 0) {
    const rest = sortRows(
      [...remaining.values()], tasksById, state.leafFilters.sortBy, state.leafFilters.dateSecondarySort,
      state.currentUser?.id
    );
    ordered.push(...rest);
    state.leafFilters.frozenOrder.push(...rest.map((n) => n.id));
  }
  return ordered;
}

function renderFilterBar(mainPanel) {
  const bar = document.createElement("div");
  bar.className = "leaf-filter-bar";
  Object.keys(STATUS_GROUPS).forEach((groupKey) => {
    const btn = document.createElement("button");
    btn.textContent = groupKey;
    btn.className = "filter-group-btn";
    btn.classList.toggle("active", state.leafFilters.statusGroup === groupKey);
    btn.onclick = () => {
      state.leafFilters.statusGroup = groupKey;
      state.leafFilters.frozenOrder = null;
      rerender();
    };
    bar.appendChild(btn);
  });

  const calBtn = document.createElement("button");
  calBtn.className = "filter-group-btn";
  calBtn.classList.toggle("active", state.calendarOpen);
  calBtn.textContent = "📅 Calendario";
  calBtn.onclick = () => {
    state.calendarOpen = !state.calendarOpen;
    rerender();
  };
  bar.appendChild(calBtn);

  mainPanel.appendChild(bar);
  // l'header della tabella (sticky, vedi .leaves-table thead th in style.css) si aggancia
  // esattamente sotto a questa barra: la sua altezza reale (non fissa, i bottoni possono
  // andare a capo) va misurata qui, non indovinata in CSS
  mainPanel.style.setProperty("--filter-bar-height", `${localRect(bar).height}px`);

  // col grafico del carico di lavoro visibile (vedi CHART_ROW_HEIGHT/isWorkloadChartVisible
  // in render_calendar.js), la <table> reale sotto va spinta più in basso di quel tanto in
  // più: l'overlay del calendario è solo disegnato SOPRA la pagina, non può spingere giù la
  // tabella vera da sé — senza questo margine aggiuntivo il grafico si sovrapporrebbe alle
  // prime barre reali sotto di esso invece di stare nello spazio riservato sopra di loro
  bar.style.marginBottom = isWorkloadChartVisible()
    ? `${parseFloat(getComputedStyle(bar).marginBottom) + CHART_ROW_HEIGHT}px`
    : "";
}

// Larghezze delle colonne: nessuna cella va mai a capo (righe tutte della stessa altezza,
// anche su uno schermo piccolo). Le colonne "corte" (progetto, status, assegnato, date,
// owner) prendono sempre la larghezza del loro contenuto più lungo, senza troncare; lo
// spazio che resta va a Titolo e Descrizione, e se non basta si tronca con "…" prima la
// Descrizione (fino a DESC_MIN_PX), poi il Titolo (fino a TITLE_MIN_PX); sotto anche a
// quello la tabella scorre in orizzontale. Le larghezze naturali si misurano su tutte le
// foglie del gruppo di stato attivo, comprese quelle escluse dal filtro Progetti (righe
// "di misura", tolte subito dopo): cambiare i progetti selezionati non sposta le colonne.
const TITLE_COL = 1;
const DESC_COL = 4;
const TITLE_MIN_PX = 140;
const DESC_MIN_PX = 80;

function fitColumns(table, mainPanel, visibleRowCount) {
  const natural = measureNaturalWidths(table);
  // le righe di misura servivano solo qui: via prima di leggere lo spazio disponibile (la
  // loro presenza può aggiungere la barra di scorrimento verticale) e prima del calendario,
  // che allinea le sue barre riga per riga sulle foglie visibili
  [...table.tBodies[0].rows].slice(visibleRowCount).forEach((tr) => tr.remove());

  const available = mainPanel.clientWidth;
  const fixedTotal = natural.reduce((sum, w, i) => (i === TITLE_COL || i === DESC_COL ? sum : sum + w), 0);
  const rest = available - fixedTotal;
  const titleNeed = natural[TITLE_COL];
  let title;
  let desc;
  if (rest >= titleNeed + DESC_MIN_PX) {
    // il titolo sta intero; alla descrizione tutto il resto (anche più del necessario: la
    // tabella occupa sempre l'intera larghezza del pannello)
    title = titleNeed;
    desc = rest - titleNeed;
  } else {
    desc = DESC_MIN_PX;
    title = Math.max(rest - DESC_MIN_PX, TITLE_MIN_PX);
  }
  const widths = natural.map((w, i) => (i === TITLE_COL ? title : i === DESC_COL ? desc : w));
  applyColumnWidths(table, widths);
}

// ridimensionare la finestra (o il pannello laterale) cambia lo spazio disponibile: si
// ridisegna la vista, che ricalcola le colonne (e riallinea il calendario, se aperto)
let resizeObserver = null;
let observedWidth = null;
let resizeTimer = null;
function watchPanelWidth(mainPanel) {
  observedWidth = mainPanel.clientWidth;
  if (resizeObserver) return;
  resizeObserver = new ResizeObserver(() => {
    if (state.currentView !== "foglie" || mainPanel.clientWidth === observedWidth) return;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (state.currentView === "foglie" && mainPanel.clientWidth !== observedWidth) rerender();
    }, 150);
  });
  resizeObserver.observe(mainPanel);
}

function renderTable(mainPanel, tasksById) {
  let leaves = state.tasks.filter((n) => isLeafForViewer(n, state.currentUser?.id));
  // un discendente di un ramo marcato "chiuso" (branch_closed_status) resta APERTO e
  // invariato altrove (Albero, Gantt, rollup...) — è solo nascosto qui in Foglie, finché il
  // ramo non viene riaperto (vedi hidden_in_foglie in app.py)
  leaves = leaves.filter((n) => !n.hidden_in_foglie);
  leaves = leaves.filter((n) => matchesStatusGroup(n, state.leafFilters.statusGroup));
  const leavesForMeasure = leaves;
  // una banana solitaria di cui SONO COMMITTENTE non ha un progetto radice mio: segue la voce
  // "🍌 BANANE" del filtro Progetti. Per l'esecutore che l'ha ricevuta, invece, è un nodo
  // vero e proprio nel suo albero e segue il progetto in cui sta, come chiunque altro
  leaves = leaves.filter(
    (n) => isSolitaryTicketOfMine(n, state.currentUser?.id, tasksById)
      ? isRootIncluded(BANANE_FILTER_KEY)
      : isRootIncluded(rootIdOf(n, tasksById))
  );
  leaves = applyFrozenOrder(leaves, tasksById);
  const visibleIds = new Set(leaves.map((n) => n.id));
  const measureOnly = leavesForMeasure.filter((n) => !visibleIds.has(n.id));

  const childrenByParent = childrenIndex(state.tasks);
  const showOwnerColumn = state.viewAllUsers && !!state.currentUser?.is_superuser;

  const table = document.createElement("table");
  table.className = "leaves-table leaves-table-fit";

  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  const onSort = (key) => {
    state.leafFilters.sortBy = key;
    state.leafFilters.frozenOrder = null;
    rerender();
  };
  headRow.appendChild(sortableHeader(SORT_LABELS.padre, "padre", state.leafFilters.sortBy, onSort));
  headRow.appendChild(document.createElement("th")).textContent = "Titolo";
  headRow.appendChild(sortableHeader(SORT_LABELS.status, "status", state.leafFilters.sortBy, onSort));
  headRow.appendChild(sortableHeader(SORT_LABELS.assegnato, "assegnato", state.leafFilters.sortBy, onSort));
  headRow.appendChild(document.createElement("th")).textContent = "Descrizione";
  headRow.appendChild(
    sortableHeader(SORT_LABELS.execution_date, "execution_date", state.leafFilters.sortBy, onSort)
  );
  headRow.appendChild(sortableHeader(SORT_LABELS.deadline, "deadline", state.leafFilters.sortBy, onSort));
  if (showOwnerColumn) headRow.appendChild(document.createElement("th")).textContent = "Owner";
  thead.appendChild(headRow);
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  [...leaves, ...measureOnly].forEach((node) => {
    const isOwner = node.owner_id === state.currentUser?.id;
    const tr = document.createElement("tr");
    tr.dataset.taskId = node.id;
    tr.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      const items = [];
      if (isOwner) {
        items.push({
          label: node.focus ? "Disattiva focus" : "Attiva focus",
          onClick: async () => {
            try {
              await setFocus(node.id, !node.focus);
              await reload();
            } catch (err) {
              alert(err.message);
            }
          },
        });
      }
      items.push({
        label: "Configurazione",
        onClick: () => openEditModal(node),
      });
      showContextMenu(e.clientX, e.clientY, items);
    });

    const tdParent = document.createElement("td");
    tdParent.textContent = rootTitle(node, tasksById);
    tr.appendChild(tdParent);

    const tdTitle = document.createElement("td");
    tdTitle.className = "leaf-title-cell";

    // wrapper interno (non la cella stessa: display:flex su un <td> ne altera il
    // comportamento come table-cell e disallinea il bordo inferiore di riga rispetto alle
    // altre colonne) che allinea testo, badge scadenza e tag dipendenze sulla stessa riga
    const titleRow = document.createElement("div");
    titleRow.className = "leaf-title-row";
    tdTitle.appendChild(titleRow);

    const titleText = document.createElement("span");
    titleText.className = "leaf-title-text";
    titleText.textContent = node.title;
    if (isSolitaryTicketOfMine(node, state.currentUser?.id, tasksById)) {
      titleText.title = "Vai nella vista Banane";
      titleText.onclick = () => jumpToTicket(node.id);
    } else {
      titleText.title = "Vai nell'albero";
      titleText.onclick = () => jumpToTree(node.id);
    }

    // 🍌 permanente (a differenza di 🙋🏻‍♂️ qui sotto): distingue una banana da una delega interna
    // nata da una foglia già del committente — stessa condizione di render_tree.js. A sinistra
    // del titolo, non a destra come gli altri badge di questa riga.
    if (node.ticket_owner_id != null) {
      titleRow.appendChild(makeBadge("🍌", "Banana ricevuta da un collega" + codeSuffix(node), null, "delegation-badge"));
    }
    // qui serve solo 🎖️: ⭐ sta sulla radice del progetto, nell'Albero
    if (node.executor_user_id === state.currentUser?.id) {
      const codeBadge = projectCodeBadge(node, state.currentUser?.id);
      if (codeBadge) titleRow.appendChild(codeBadge);
    }
    titleRow.appendChild(titleText);

    // pallino rosso permanente: foglia aperta, non delegata, di un progetto con codice,
    // priva di tempo stimato — stesso incentivo del rollup "tutto o niente", qui visibile
    // subito sulla foglia stessa (vedi missingEstimateOnCodedProject in render_tree.js)
    if (
      node.label === "APERTO" && node.status !== STATUS_IN_LISTA
      && !node.assegnato && node.executor_user_id == null
      && node.estimated_days == null && node.effective_project_code != null
    ) {
      const dot = document.createElement("span");
      dot.className = "missing-estimate-dot";
      dot.title = "Foglia aperta di un progetto con codice, senza tempo stimato";
      titleRow.appendChild(dot);
    }

    // il rosso (scaduto) prevale sul giallo (preavviso 7gg) se coincidono, come nell'albero
    if (node.expired) titleRow.appendChild(makeBadge("⏰", "Deadline superata"));
    else if (node.deadline_approaching) {
      titleRow.appendChild(makeBadge("⚠️", "Deadline entro 7 giorni", "#f9a825", "deadline-warning-badge"));
    }

    // 🙋🏻‍♂️ è mirato alle due fasi di attesa-decisione (accettazione della delega, conferma del
    // completamento), non un indicatore permanente "questo task è delegato" — vedi la stessa
    // condizione in render_tree.js
    if (node.executor_user_id != null && (node.delegation_status === "in_attesa" || node.completion_pending)) {
      const tooltip = node.completion_pending
        ? (isOwner ? "Completamento in attesa di conferma del committente" : "Completamento da confermare")
        : (isOwner ? `Delegato da: ${node.committente_username} (in attesa)` : `Delegato a: ${node.executor_username} (in attesa)`);
      titleRow.appendChild(makeBadge(PENDING_DECISION_SYMBOL, tooltip, null, "delegation-badge"));
    }

    // due tag distinti, uno per tipo di dipendenza, entrambi accanto al titolo: quello
    // verso foglie (rosa) accende/spegne l'evidenziazione delle righe dipendenti in questa
    // stessa vista; quello verso rami (viola), subito alla sua destra, porta all'albero
    // (unico posto dove un ramo è visibile). Entrambi compaiono solo se la dipendenza è
    // ancora "aperta" (per un ramo: se contiene almeno una foglia aperta, ricorsivamente —
    // un ramo non ha uno status proprio) — una dipendenza interamente chiusa non blocca più
    // nulla, quindi non ha senso segnalarla
    const leafDeps = (node.dependency_ids || [])
      .map((id) => tasksById[id])
      .filter((dep) => dep && isLeaf(dep));
    const branchDeps = (node.dependency_ids || [])
      .map((id) => tasksById[id])
      .filter((dep) => dep && !isLeaf(dep));

    const openLeafDeps = leafDeps.filter(isOpenLeaf);
    const openBranchDeps = branchDeps
      .map((branch) => ({ branch, openLeaves: openLeafDescendants(branch, childrenByParent) }))
      .filter((entry) => entry.openLeaves.length > 0);

    if (openLeafDeps.length > 0 || openBranchDeps.length > 0) {
      // insieme evidenziato dal tag "foglie": le dipendenze-foglia dirette aperte, più —
      // per ogni dipendenza-ramo ancora aperta — tutte le sue foglie aperte, scese
      // ricorsivamente dentro eventuali sotto-rami
      const highlightIds = new Set([
        ...openLeafDeps.map((d) => d.id),
        ...openBranchDeps.flatMap((entry) => entry.openLeaves.map((l) => l.id)),
      ]);
      const leafTag = document.createElement("button");
      leafTag.className = "deps-branch-badge";
      leafTag.textContent = "🔗";
      leafTag.classList.toggle("active", state.highlightedDepsSourceId === node.id);
      const titleLines = [
        ...openLeafDeps.map((d) => d.title),
        ...openBranchDeps.flatMap((entry) => entry.openLeaves.map((l) => l.title)),
      ];
      leafTag.title = `Dipendenze foglie aperte:\n${titleLines.join("\n")}`;
      leafTag.onclick = () => toggleDependencyHighlight(node, highlightIds);
      titleRow.appendChild(leafTag);
    }

    if (openBranchDeps.length > 0) {
      const branchTag = document.createElement("button");
      branchTag.className = "deps-branch-badge deps-branch-badge-violet";
      branchTag.textContent = "🔗";
      branchTag.title = `Dipendenze rami (con foglie ancora aperte):\n${openBranchDeps.map((entry) => entry.branch.title).join("\n")}`;
      // solo il salto all'albero, senza accendere l'evidenziazione gialla (che essendo
      // stato globale resterebbe accesa anche tornando su questa vista) — l'evidenziazione
      // "sei arrivato qui" nell'albero la dà comunque jumpToTree per conto suo
      branchTag.onclick = () => jumpToTree(openBranchDeps[0].branch.id);
      titleRow.appendChild(branchTag);
    }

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

    const tdAssegnato = document.createElement("td");
    tdAssegnato.textContent = delegationCellText(node, state.currentUser?.id) || "—";
    tr.appendChild(tdAssegnato);

    const tdDesc = document.createElement("td");
    // testo intero: lo tronca la larghezza della colonna (ellissi CSS), il tooltip lo mostra
    tdDesc.textContent = node.description || "";
    if (node.description) tdDesc.title = node.description;
    tr.appendChild(tdDesc);

    const tdExecutionDate = document.createElement("td");
    tdExecutionDate.append(node.execution_date || "—");
    if (node.execution_passed) {
      tdExecutionDate.appendChild(makeBadge("..........", "Data di esecuzione superata"));
    }
    tr.appendChild(tdExecutionDate);

    const tdDeadline = document.createElement("td");
    tdDeadline.append(node.deadline || "—");
    tr.appendChild(tdDeadline);

    if (showOwnerColumn) {
      const tdOwner = document.createElement("td");
      tdOwner.textContent = node.owner_username || "—";
      tr.appendChild(tdOwner);
    }

    if (state.highlightedDepsIds.has(node.id)) tr.classList.add("row-dep-highlight");

    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  mainPanel.appendChild(table);
  fitColumns(table, mainPanel, leaves.length);
  watchPanelWidth(mainPanel);
  return leaves;
}

function renderChecklist(sidePanel) {
  const box = document.createElement("div");
  box.className = "root-checklist";

  const heading = document.createElement("h3");
  heading.textContent = "Progetti";
  box.appendChild(heading);

  const actions = document.createElement("div");
  actions.className = "root-checklist-actions";
  const selectAllBtn = document.createElement("button");
  selectAllBtn.textContent = "Seleziona tutti";
  selectAllBtn.onclick = () => {
    // null = nessun filtro, coerente col comportamento di default (include anche i
    // progetti creati in seguito, a differenza di un Set con gli id attuali)
    state.leafFilters.rootIds = null;
    state.leafFilters.frozenOrder = null;
    rerender();
  };
  const deselectAllBtn = document.createElement("button");
  deselectAllBtn.textContent = "Deseleziona tutti";
  deselectAllBtn.onclick = () => {
    state.leafFilters.rootIds = new Set();
    state.leafFilters.frozenOrder = null;
    rerender();
  };
  actions.appendChild(selectAllBtn);
  actions.appendChild(deselectAllBtn);
  box.appendChild(actions);

  // filtro rapido per presenza del codice progetto: riusa lo stesso state.leafFilters.rootIds
  // già usato dai checkbox sotto (imposta direttamente l'insieme dei progetti radice che
  // rispettano il criterio), nessun nuovo stato da introdurre
  const codeActions = document.createElement("div");
  codeActions.className = "root-checklist-actions";
  const withCodeBtn = document.createElement("button");
  withCodeBtn.textContent = "Con codice";
  withCodeBtn.onclick = () => {
    state.leafFilters.rootIds = new Set(
      getRootNodes(state.tasks).filter((r) => r.effective_project_code != null).map((r) => r.id)
    );
    state.leafFilters.frozenOrder = null;
    rerender();
  };
  const withoutCodeBtn = document.createElement("button");
  withoutCodeBtn.textContent = "Senza codice";
  withoutCodeBtn.onclick = () => {
    state.leafFilters.rootIds = new Set(
      getRootNodes(state.tasks).filter((r) => r.effective_project_code == null).map((r) => r.id)
    );
    state.leafFilters.frozenOrder = null;
    rerender();
  };
  codeActions.appendChild(withCodeBtn);
  codeActions.appendChild(withoutCodeBtn);
  box.appendChild(codeActions);

  const entries = filterEntries();
  entries.forEach(({ key, label: text }) => {
    const label = document.createElement("label");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = isRootIncluded(key);
    checkbox.onchange = () => {
      if (state.leafFilters.rootIds === null) {
        state.leafFilters.rootIds = new Set(entries.map((e) => e.key));
      }
      if (checkbox.checked) state.leafFilters.rootIds.add(key);
      else state.leafFilters.rootIds.delete(key);
      state.leafFilters.frozenOrder = null;
      rerender();
    };
    label.appendChild(checkbox);
    label.appendChild(document.createTextNode(" " + text));
    box.appendChild(label);
  });

  sidePanel.appendChild(box);
}

export function renderLeaves(mainPanel, sidePanel) {
  const tasksById = byId(state.tasks);
  includeNewRoots();
  renderFilterBar(mainPanel);
  // il pannello "Progetti" va popolato PRIMA della tabella: parte vuoto (display:none via
  // CSS) e la sua larghezza reale (280px) si aggiunge solo una volta riempito, restringendo
  // #main-panel — misurare le colonne della tabella (per il calendario) prima di questo
  // punto le misurerebbe temporaneamente troppo larghe
  renderChecklist(sidePanel);
  const leaves = renderTable(mainPanel, tasksById);
  if (state.calendarOpen) renderCalendarOverlay(mainPanel, leaves);
}
