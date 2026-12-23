import { fetchTasks, fetchWorkload } from "./api.js";

// chiave d'appoggio in state.expandedIds per il nodo "utente" fittizio in cima all'Albero
// (solo grafico, non un vero task — vedi render_tree.js): mai un vero id di task, così non
// collide mai con quelli reali. Presente di default (espanso), così la prima apertura
// dell'app resta visivamente identica a prima di questa funzionalità.
export const USER_ROOT_KEY = "__user_root__";

export const state = {
  tasks: [],
  workloadUsers: [], // dati della vista "Carico di lavoro" (GET /workload), caricati on-demand
  expandedWorkloadUserIds: new Set(),
  // id utente -> il suo grafico storico è aperto (indipendente dall'espansione della riga
  // utente: il grafico non è sempre visibile, va aperto a parte col suo bottone freccia)
  expandedWorkloadChartUserIds: new Set(),
  // granularità condivisa fra tutti i grafici storici degli utenti espansi (render_workload_chart.js)
  workloadGranularity: "settimana",
  // id dei singoli task (progetti/deleghe) con la spunta "grafico" attiva, sovrapposti al
  // grafico globale del rispettivo utente — condiviso perché gli id sono univoci in tutta l'app
  workloadCheckedEntryIds: new Set(),
  currentUser: null, // { id, username, is_superuser } dopo login/fetchMe riusciti, altrimenti null
  // vista di supervisione, solo per un superuser (vedi toggle "Vedi tutto" in main.js):
  // GET /tasks?all=1 invece che i soli task propri come owner/committente
  viewAllUsers: false,
  currentView: "albero",
  expandedIds: new Set([USER_ROOT_KEY]),
  searchText: "",
  leafFilters: {
    statusGroup: "APERTE",
    rootIds: null, // null = tutti i progetti visibili
    // voci del filtro Progetti già viste con rootIds attivo: un progetto nato dopo non è
    // stato escluso dall'utente, quindi entra spuntato (vedi includeNewRoots)
    knownRootIds: null,
    sortBy: "status",
    dateSecondarySort: null, // null | "execution_date" | "deadline" (bottoni EX/DL nel calendario)
    // ordine "congelato" delle righe di Foglie (elenco di id), per non far saltare di
    // posizione una riga quando si sposta una barra nel calendario — vedi applyFrozenOrder
    // in render_leaves.js. Condiviso con render_calendar.js (bottone di aggiornamento nella
    // toolbar del calendario), quindi qui in state.js e non solo variabile di modulo.
    frozenOrder: null,
  },
  selectedNodeId: null, // nodo evidenziato, di cui il pannello Messaggi mostra qualcosa
  chatOpen: false, // true = la sua chat; false = l'elenco delle chat del suo sottoalbero
  chatListRootId: null, // ramo al cui elenco torna la freccia della chat; null = nessuna freccia
  focusMessageInput: false, // porta il cursore nella casella di scrittura al prossimo render
  scrollToNodeId: null,
  highlightedDepsSourceId: null, // id del task il cui bottone "Dipendenze" è attivo
  highlightedDepsIds: new Set(), // id dei nodi dipendenza da evidenziare in giallo
  calendarOpen: false,
  calendarMode: "timeline", // "timeline" (barre EX/DL a bucket) | "planning" (lavagna oraria usa-e-getta)
  calendarGranularity: "giorno", // "giorno" | "settimana" | "mese" | "anno" (valida solo in modalità "timeline")
  calendarLeftOffset: null, // px da sinistra di #main-panel al bordo sinistro del calendario; null = default
  planningBlocks: [], // blocchi della vista Pianificazione, caricati on-demand (vedi refreshPlanningBlocks in render_planning.js)
  // px, larghezza di #side-panel per vista; assente = default CSS (metà in ALBERO, un quarto
  // in BANANE)
  sidePanelWidths: {},
  treeSort: "created", // ordine delle foglie in ALBERO: "created" | "status" | "deadline"
  treeShowClosed: true, // in ALBERO si vedono anche i task chiusi
  // nodo a cui si è saltati con jumpToTree: visibile in ALBERO anche se chiuso
  treeRevealedId: null,
};

let renderCallback = () => {};

export function onRender(cb) {
  renderCallback = cb;
}

export function rerender() {
  renderCallback();
}

// numero progressivo delle richieste: una risposta arrivata dopo quella di una richiesta
// partita più tardi è vecchia e va scartata. Serve dal refresh automatico al clic
// (auto_refresh.js): il suo GET parte al clic, prima che l'azione del clic abbia salvato,
// e senza questo controllo potrebbe arrivare per ultimo e ridisegnare dati di prima.
let tasksRequestSeq = 0;
let workloadRequestSeq = 0;

// shouldApply (facoltativa): ricontrollata all'arrivo della risposta, se dà false i dati
// vengono scartati senza ridisegnare (es. nel frattempo si è aperto un modale)
export async function reload({ shouldApply } = {}) {
  const seq = ++tasksRequestSeq;
  const tasks = await fetchTasks(state.viewAllUsers && !!state.currentUser?.is_superuser);
  if (seq !== tasksRequestSeq || (shouldApply && !shouldApply())) return;
  state.tasks = tasks;
  rerender();
}

export async function reloadWorkload({ shouldApply } = {}) {
  const seq = ++workloadRequestSeq;
  const users = await fetchWorkload();
  if (seq !== workloadRequestSeq || (shouldApply && !shouldApply())) return;
  state.workloadUsers = users;
  rerender();
}
