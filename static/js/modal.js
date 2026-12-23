import {
  createTask, updateTask, setFocus, recomputeRollup,
  fetchUsers, delegateTask, acceptDelegation, acceptDelegationAsTicket, declineDelegation,
  cancelDelegation, withdrawDelegation, ackCancelNotice, removeDependency, addDependency, confirmCompletion, rejectCompletion,
} from "./api.js";
import {
  STATUS_META, CLOSED_STATUSES, BRANCH_CLOSED_STATUSES, isLeaf, buildTree,
  splitEstimatedDays, combineEstimatedDays, formatEstimatedDays,
} from "./utils.js";
import { state, reload } from "./state.js";
import { renderChecklist } from "./checklist.js";
import { showConfirmDialog } from "./confirm_dialog.js";
import { closeNotifications, refreshNotifications } from "./notifications.js";

const overlay = document.getElementById("modal-overlay");
const form = document.getElementById("node-form");
const titleEl = document.getElementById("modal-title");
const fieldTitle = document.getElementById("field-title");
const fieldDescription = document.getElementById("field-description");
const fieldDescriptionCounter = document.getElementById("field-description-counter");
const fieldDeadline = document.getElementById("field-deadline");
const fieldDeadlineLabel = document.getElementById("field-deadline-label");
const fieldExecutionDate = document.getElementById("field-execution-date");
const fieldDatesEditableRow = document.getElementById("field-dates-editable-row");
const fieldDatesComputedWrapper = document.getElementById("field-dates-computed-wrapper");
const fieldDatesComputed = document.getElementById("field-dates-computed");
const fieldEstimatedEditableRow = document.getElementById("field-estimated-editable-row");
const fieldEstimatedComputedWrapper = document.getElementById("field-estimated-computed-wrapper");
const fieldEstimatedComputed = document.getElementById("field-estimated-computed");
const fieldEstimatedDaysPart = document.getElementById("field-estimated-days-part");
const fieldEstimatedHoursPart = document.getElementById("field-estimated-hours-part");
const fieldCaricoLavoro = document.getElementById("field-carico-lavoro");
const fieldCaricoLavoroBranch = document.getElementById("field-carico-lavoro-branch");
// deve combaciare con STATUS_META[9]/STATUS_COMPLETATO in app.py: nessuna delle due parti
// espone questo valore come costante condivisa, va tenuto sincronizzato a mano
const STATUS_COMPLETATO = 9;
const fieldProjectCodeRow = document.getElementById("field-project-code-row");
const fieldProjectCodeEditableWrapper = document.getElementById("field-project-code-editable-wrapper");
const fieldProjectCodeReadonlyWrapper = document.getElementById("field-project-code-readonly-wrapper");
const fieldProjectCodeReadonly = document.getElementById("field-project-code-readonly");
const fieldProjectCodeNumber = document.getElementById("field-project-code-number");
const fieldProjectCodeYear = document.getElementById("field-project-code-year");
const fieldLabelWrapper = document.getElementById("field-label-wrapper");
const fieldLabel = document.getElementById("field-label");
const fieldStatusOpenWrapper = document.getElementById("field-status-open-wrapper");
const fieldStatusComputed = document.getElementById("field-status-computed");
const fieldStatusClosedWrapper = document.getElementById("field-status-closed-wrapper");
const fieldStatus = document.getElementById("field-status");
const fieldAssegnato = document.getElementById("field-assegnato");
const fieldAssegnatoEsternaWrapper = document.getElementById("field-assegnato-esterna-wrapper");
const fieldAssegnazioneEditableWrapper = document.getElementById("field-assegnazione-editable-wrapper");
const fieldAssegnazioneInternaControls = document.getElementById("field-assegnazione-interna-controls");
const fieldAssegnatoInterna = document.getElementById("field-assegnato-interna");
const delegaBtn = document.getElementById("delega-btn");
const delegaBananaBtn = document.getElementById("delega-banana-btn");
const ritiraEsternaBtn = document.getElementById("ritira-esterna-btn");
const fieldAssegnazioneExecutorWrapper = document.getElementById("field-assegnazione-executor-wrapper");
const fieldAssegnazioneExecutorInfo = document.getElementById("field-assegnazione-executor-info");
const fieldAssegnazioneExecutorActions = document.getElementById("field-assegnazione-executor-actions");
const acceptDelegationBtn = document.getElementById("accept-delegation-btn");
const acceptAsTicketBtn = document.getElementById("accept-as-ticket-btn");
const declineDelegationBtn = document.getElementById("decline-delegation-btn");
const fieldAssegnazioneCommittenteWrapper = document.getElementById("field-assegnazione-committente-wrapper");
const fieldAssegnazioneCommittenteInfo = document.getElementById("field-assegnazione-committente-info");
const completamentoConfermaWrapper = document.getElementById("field-completamento-conferma");
const confirmCompletionBtn = document.getElementById("confirm-completion-btn");
const rejectCompletionBtn = document.getElementById("reject-completion-btn");
const annullaDelegaWrapper = document.getElementById("field-annulla-delega");
const cancelDelegationBtn = document.getElementById("cancel-delegation-btn");
const annullaDelegaHint = document.getElementById("annulla-delega-hint");
const cancelNoticeWrapper = document.getElementById("field-cancel-notice");
const cancelNoticeText = document.getElementById("field-cancel-notice-text");
const dependenciesSummary = document.getElementById("dependencies-summary");
const dependenciesPickerBtn = document.getElementById("dependencies-picker-btn");
const dependenciesPickerRemote = document.getElementById("dependencies-picker-remote");
const fieldFocusWrapper = document.getElementById("field-focus-wrapper");
const fieldFocus = document.getElementById("field-focus");
const fieldBranchCloseRow = document.getElementById("field-branch-close-row");
const fieldBranchLabel = document.getElementById("field-branch-label");
const fieldBranchStatusClosedWrapper = document.getElementById("field-branch-status-closed-wrapper");
const fieldBranchStatus = document.getElementById("field-branch-status");
const nodeFieldset = document.getElementById("node-fieldset");
const cancelBtn = document.getElementById("modal-cancel");
const modalSubmit = document.getElementById("modal-submit");
const checklistWrapper = document.getElementById("checklist-wrapper");
const checklistContainer = document.getElementById("checklist-container");

const pickerOverlay = document.getElementById("dependency-picker-overlay");
const pickerTreeEl = document.getElementById("dependency-picker-tree");
const pickerConfirmBtn = document.getElementById("dependency-picker-confirm");
const pickerCancelBtn = document.getElementById("dependency-picker-cancel");

let mode = "create";
let editingId = null;
let creatingParentId = null;
let afterSaveCallback = () => {};
let selectedDependencyIds = new Set();
// dipendenze verso task che l'utente non vede (foglia delegata che dipende da un task del
// committente): id -> {title, deadline, owner_username}, da /tasks (external_dependencies)
let externalDependencies = new Map();
// chi può togliere una dipendenza con la ✕ del riepilogo: "local" = l'owner, la toglie dalla
// selezione e vale al Salva (come il picker); "remote" = il committente di una foglia
// delegata, per cui il form è in sola lettura: la toglie subito sul server; null = nessuno
let dependencyRemoveMode = null;
let pickerSnapshotIds = new Set(); // selezione all'apertura del picker, per Annulla e "remote"
let editingIsLeaf = true; // un nodo nuovo è sempre una foglia
let cancelDelegationMode = null; // "withdraw" (in attesa) o "cancel" (accettata), vedi applyAssegnazioneSection

// stesso formato di fmtPercent in render_workload.js (carico_lavoro è già arrotondato lato
// server): "—" solo in creazione, quando il nodo non esiste ancora e non c'è nulla da
// calcolare finché non viene salvato
function formatCaricoLavoro(value) {
  return value == null ? "—" : `${value}%`;
}

function populateClosedStatusOptions(selectEl, statuses) {
  selectEl.innerHTML = "";
  [...statuses].sort((a, b) => a - b).forEach((status) => {
    const opt = document.createElement("option");
    opt.value = status;
    opt.textContent = `${STATUS_META[status].symbol} ${STATUS_META[status].label}`;
    selectEl.appendChild(opt);
  });
}
populateClosedStatusOptions(fieldStatus, CLOSED_STATUSES);
populateClosedStatusOptions(fieldBranchStatus, BRANCH_CLOSED_STATUSES);

function getDescendantIds(nodeId) {
  const ids = [];
  const stack = [nodeId];
  while (stack.length) {
    const current = stack.pop();
    state.tasks.forEach((t) => {
      if (t.parent_id === current) {
        ids.push(t.id);
        stack.push(t.id);
      }
    });
  }
  return ids;
}

function updateDependenciesSummary() {
  dependenciesSummary.innerHTML = "";
  if (selectedDependencyIds.size === 0) {
    dependenciesSummary.textContent = "Nessuna";
    return;
  }
  // una riga per dipendenza (non un elenco separato da virgole): il riquadro cresce verso
  // il basso e oltre la sua altezza massima scorre, invece di troncare con l'ellissi
  [...selectedDependencyIds].forEach((id) => {
    const t = state.tasks.find((x) => x.id === id);
    const ext = externalDependencies.get(id);
    const line = document.createElement("div");
    line.className = "dependency-line";
    const text = document.createElement("span");
    if (t) {
      text.textContent = t.title;
    } else if (ext) {
      // non è un nodo del proprio albero: titolo, deadline e responsabile bastano a capire
      // cosa si sta aspettando e da chi
      const scad = ext.deadline ? ` — scad. ${ext.deadline.split("-").reverse().join("/")}` : "";
      text.textContent = `${ext.title}${scad} — ${ext.owner_username}`;
      text.title = "Task di un altro utente, non presente nel tuo albero";
      line.classList.add("dependency-line-external");
    } else {
      text.textContent = `#${id}`;
    }
    line.appendChild(text);
    if (dependencyRemoveMode) line.appendChild(dependencyRemoveButton(id));
    dependenciesSummary.appendChild(line);
  });
}

// uno <span>, non un <button>: per il committente il <fieldset> del form è disabilitato e
// disabiliterebbe anche un bottone al suo interno
function dependencyRemoveButton(id) {
  const x = document.createElement("span");
  x.className = "dependency-remove";
  x.textContent = "✕";
  x.title = "Togli questa dipendenza";
  x.onclick = async () => {
    if (dependencyRemoveMode === "remote") {
      try {
        await removeDependency(editingId, id);
        afterSaveCallback();
      } catch (err) {
        alert(err.message);
        return;
      }
    }
    selectedDependencyIds.delete(id);
    updateDependenciesSummary();
    applyOpenTaskRules();
  };
  return x;
}

// ---------------------------------------------------------------------------
// Validazione / visibilità campi per LABEL=APERTO (regole 1-5)
// ---------------------------------------------------------------------------

// il calendarietto della Deadline si apre sul mese di EX (se futura) e non fa scegliere giorni
// precedenti: con `min` il browser parte dal primo mese ammesso invece che da oggi. Solo su
// una foglia aperta: altrove un valore fuori da `min` bloccherebbe il Salva
function syncDeadlineMin() {
  fieldDeadline.min = editingIsLeaf && fieldLabel.value === "APERTO" ? fieldExecutionDate.value : "";
}

function applyOpenTaskRules() {
  syncDeadlineMin();
  const dl = fieldDeadline.value;
  const ex = fieldExecutionDate.value;

  let invalid = false;
  if (ex && !dl) invalid = true;
  if (ex && dl && dl < ex) invalid = true;

  fieldDeadlineLabel.classList.toggle("field-warning", invalid);
  modalSubmit.disabled = invalid;
  if (!(ex && dl)) fieldAssegnato.value = "";
  applyAssegnazioneRules();
}

// campi Interna/Esterna e bottoni Delega: separata da applyOpenTaskRules perché va riapplicata
// anche dopo applyCompletionLock(false), che riabilita in blocco ogni controllo del form
function applyAssegnazioneRules() {
  const canAssign = !!(fieldExecutionDate.value && fieldDeadline.value) && fieldLabel.value === "APERTO";
  fieldAssegnato.disabled = !canAssign;
  fieldAssegnatoInterna.disabled = !canAssign;
  // il bottone Delega resta inattivo finché non è indicato un esecutore, interno o esterno
  const hasExecutor = !!fieldAssegnatoInterna.value || !!fieldAssegnato.value.trim();
  delegaBtn.disabled = !canAssign || !hasExecutor;
  // banana: solo verso un collega registrato (come per la creazione di un ticket)
  delegaBananaBtn.disabled = !canAssign || !fieldAssegnatoInterna.value || !!fieldAssegnato.value.trim();
}

fieldDeadline.addEventListener("change", () => {
  if (fieldDeadline.value && !fieldExecutionDate.value) {
    fieldExecutionDate.value = new Date().toISOString().slice(0, 10);
  }
  applyOpenTaskRules();
});
fieldExecutionDate.addEventListener("change", applyOpenTaskRules);

fieldAssegnato.addEventListener("input", applyOpenTaskRules);
fieldAssegnatoInterna.addEventListener("change", applyOpenTaskRules);

// il focus ha effetto immediato (come dal menu contestuale dell'albero), non è
// parte del payload salvato con "Salva": un solo task alla volta può averlo
fieldFocus.addEventListener("change", async () => {
  if (editingId === null) return;
  const desired = fieldFocus.checked;
  try {
    await setFocus(editingId, desired);
    await reload();
  } catch (err) {
    fieldFocus.checked = !desired;
    alert(err.message);
  }
});

function updateLabelVisibility(node) {
  syncDeadlineMin();
  const label = fieldLabel.value;
  const openMode = label === "APERTO";

  // un ramo non ha mai uno status proprio (solo le foglie ce l'hanno, vedi isLeaf/label nel
  // backend): nessuno dei due riquadri Status ha senso per lui — senza questo, un ramo
  // mostrava comunque "Status (calcolato automaticamente)" con "(calcolato al salvataggio)",
  // fuorviante perché per un ramo non verrà mai calcolato nulla
  if (!editingIsLeaf) {
    fieldStatusOpenWrapper.classList.add("hidden");
    fieldStatusClosedWrapper.classList.add("hidden");
    modalSubmit.disabled = false;
    fieldDeadlineLabel.classList.remove("field-warning");
    return;
  }

  fieldStatusOpenWrapper.classList.toggle("hidden", !openMode);
  fieldStatusClosedWrapper.classList.toggle("hidden", openMode);

  if (openMode && node && node.status) {
    const meta = STATUS_META[node.status];
    fieldStatusComputed.textContent = `${meta.symbol} ${meta.label}`;
  } else if (openMode) {
    fieldStatusComputed.textContent = "(calcolato al salvataggio)";
  }

  if (!openMode) {
    modalSubmit.disabled = false;
    fieldDeadlineLabel.classList.remove("field-warning");
    applyAssegnazioneRules();
  } else {
    applyOpenTaskRules();
  }
}
fieldLabel.addEventListener("change", () => updateLabelVisibility(null));

// ---------------------------------------------------------------------------
// Assegnazione: Interna (utente registrato) / Esterna (nome libero), a 3 stati —
// editabile (owner, non delegato), sola lettura per l'esecutore (delegato interno,
// con eventuali Accetta/Rifiuta), sola lettura per il committente
// ---------------------------------------------------------------------------

async function populateInternaSelect() {
  try {
    const users = await fetchUsers();
    const current = fieldAssegnatoInterna.value;
    fieldAssegnatoInterna.innerHTML = '<option value="">—</option>';
    users.forEach((u) => {
      const opt = document.createElement("option");
      opt.value = u.username;
      opt.textContent = u.username;
      fieldAssegnatoInterna.appendChild(opt);
    });
    fieldAssegnatoInterna.value = current;
  } catch (err) {
    // silenzioso: se la lista utenti non arriva resta solo l'opzione vuota,
    // non deve bloccare l'apertura del resto del modale
  }
}

// nodo nuovo: si può delegare subito, senza salvarlo e riaprirlo (vedi createAndDelegate)
function applyAssegnazioneCreateMode() {
  fieldAssegnazioneEditableWrapper.classList.remove("hidden");
  fieldAssegnazioneInternaControls.classList.remove("hidden");
  fieldAssegnatoEsternaWrapper.classList.remove("hidden");
  fieldAssegnatoInterna.value = "";
  populateInternaSelect();
  delegaBtn.classList.remove("hidden");
  delegaBananaBtn.classList.remove("hidden");
  ritiraEsternaBtn.classList.add("hidden");
  fieldAssegnazioneExecutorWrapper.classList.add("hidden");
  fieldAssegnazioneCommittenteWrapper.classList.add("hidden");
  completamentoConfermaWrapper.classList.add("hidden");
  annullaDelegaWrapper.classList.add("hidden");
  cancelNoticeWrapper.classList.add("hidden");
}

// creazione di un ticket: niente bottoni Delega, la delega è implicita nel Salva —
// submitForm incatena createTask+delegateTask in un solo submit. Niente
// delega esterna: un ticket è concepito per un collega specifico e registrato, un nome
// libero non ha un modo sensato di "ricevere" un ticket nella sua vista Ticket
function applyAssegnazioneTicketCreateMode() {
  fieldAssegnazioneEditableWrapper.classList.remove("hidden");
  fieldAssegnazioneInternaControls.classList.remove("hidden");
  fieldAssegnatoEsternaWrapper.classList.add("hidden");
  fieldAssegnato.value = "";
  fieldAssegnatoInterna.value = "";
  populateInternaSelect();
  delegaBtn.classList.add("hidden");
  delegaBananaBtn.classList.add("hidden");
  ritiraEsternaBtn.classList.add("hidden");
  fieldAssegnazioneExecutorWrapper.classList.add("hidden");
  fieldAssegnazioneCommittenteWrapper.classList.add("hidden");
  completamentoConfermaWrapper.classList.add("hidden");
  annullaDelegaWrapper.classList.add("hidden");
  cancelNoticeWrapper.classList.add("hidden");
}

// nodo esistente: 3 stati mutuamente esclusivi in base a chi guarda e se è già delegato
// internamente (la delega esterna, che non tocca owner_id, resta nel ramo "editabile")
function applyAssegnazioneSection(node, isOwner) {
  fieldAssegnazioneEditableWrapper.classList.add("hidden");
  fieldAssegnazioneExecutorWrapper.classList.add("hidden");
  fieldAssegnazioneCommittenteWrapper.classList.add("hidden");
  completamentoConfermaWrapper.classList.add("hidden");
  annullaDelegaWrapper.classList.add("hidden");
  cancelNoticeWrapper.classList.add("hidden");

  // il committente ha annullato la delega: il task è diventato un'attività personale
  // dell'esecutore, che lo legge qui (l'avviso si spegne all'apertura, vedi openEditModal)
  if (isOwner && node.cancel_notice_username) {
    cancelNoticeText.textContent =
      `«${node.title}» non serve più: ${node.cancel_notice_username} ha annullato la richiesta. `
      + "Resta nel tuo albero come attività tua: puoi continuarla o eliminarla quando vuoi.";
    cancelNoticeWrapper.classList.remove("hidden");
  }

  const delegatedInternally = node.executor_user_id != null;
  // per il committente il nodo resta "quella foglia delegata" anche se l'esecutore l'ha
  // trasformato in un ramo (i figli reali, di un altro owner, non gli sono comunque mai
  // visibili — vedi isLeafForViewer): solo per lui la sezione resta valida anche su un ramo
  // (all'esecutore, sul ramo, serve per sapere se il completamento è in attesa o rifiutato)
  if (!isLeaf(node) && !delegatedInternally) return; // ramo vero, mai delegato
  const stato = node.delegation_status === "accettata" ? "accettata" : "in attesa";
  // il completamento in attesa non è un nuovo valore di delegation_status (resta 'accettata'
  // per tutta questa fase, vedi completion_pending in app.py): il suffisso è solo testuale
  const completamentoSuffix = node.completion_pending ? " — in attesa di conferma del completamento"
    : node.completion_decision === "confermato" ? " — completamento confermato"
    : node.completion_decision === "rifiutato" ? " — completamento rifiutato" : "";

  if (!isOwner) {
    fieldAssegnazioneCommittenteWrapper.classList.remove("hidden");
    fieldAssegnazioneCommittenteInfo.textContent = delegatedInternally
      ? `Delegato a: ${node.executor_username} (${stato})${completamentoSuffix}`
      : "—";
    if (delegatedInternally && node.completion_pending) {
      completamentoConfermaWrapper.classList.remove("hidden");
    }
    // mirror di withdraw_delegation / cancel_delegation in app.py. Prima dell'accettazione
    // "Ritira": torna una foglia normale del committente, senza avvisi (es. delega fatta per
    // sbaglio). Dopo: "Annulla", solo se non chiusa e senza un completamento in attesa (lì si
    // decide con Conferma/Rifiuta) — l'esecutore viene avvisato e il task resta a lui
    const isCommittente = delegatedInternally && node.committente_user_id === state.currentUser?.id;
    const banana = node.ticket_owner_id != null;
    cancelDelegationMode = null;
    if (isCommittente && node.delegation_status !== "accettata") {
      cancelDelegationMode = "withdraw";
      cancelDelegationBtn.textContent = banana ? "Ritira banana" : "Ritira delega";
      annullaDelegaHint.textContent = "Delegato per sbaglio? Finché non è accettata puoi ritirarla: "
        + "il task torna una tua attività normale, senza avvisi.";
    } else if (isCommittente && !node.completion_pending && !CLOSED_STATUSES.has(node.status)) {
      cancelDelegationMode = "cancel";
      cancelDelegationBtn.textContent = banana ? "Annulla banana" : "Annulla delega";
      annullaDelegaHint.textContent = "Il lavoro non serve più? Annullando, l'esecutore viene "
        + "avvisato e il task resta a lui come attività personale.";
    }
    if (cancelDelegationMode) annullaDelegaWrapper.classList.remove("hidden");
    return;
  }

  if (delegatedInternally) {
    fieldAssegnazioneExecutorWrapper.classList.remove("hidden");
    fieldAssegnazioneExecutorInfo.textContent = `Delegato da: ${node.committente_username} (${stato})${completamentoSuffix}`
      + (node.completion_decision === "rifiutato" ? ": riapri o aggiungi una sotto-attività, poi completala di nuovo" : "");
    // in attesa: Accetta + Rifiuta. Già accettata: solo un bottone per restituire il task,
    // rietichettato — stessa azione di backend (decline-delegation), significato diverso
    const pending = node.delegation_status !== "accettata";
    // un ramo non si può restituire (vedi decline_delegation), solo accettare
    fieldAssegnazioneExecutorActions.classList.toggle("hidden", !isLeaf(node) && !pending);
    declineDelegationBtn.classList.toggle("hidden", !isLeaf(node));
    acceptDelegationBtn.classList.toggle("hidden", !pending);
    // ha senso solo su una delega pendente "normale" (una banana lo è già)
    acceptAsTicketBtn.classList.toggle("hidden", !pending || node.ticket_owner_id != null);
    declineDelegationBtn.textContent = pending ? "Rifiuta" : "Interrompi delega";
  } else {
    fieldAssegnazioneEditableWrapper.classList.remove("hidden");
    fieldAssegnazioneInternaControls.classList.remove("hidden");
    // un ticket (anche se rifiutato/interrotto e quindi momentaneamente senza esecutore, di
    // nuovo qui in questo ramo "non ancora delegato") non offre mai la delega esterna: stessa
    // ragione della creazione, vedi applyAssegnazioneTicketCreateMode
    fieldAssegnatoEsternaWrapper.classList.toggle("hidden", node.ticket_owner_id != null);
    delegaBtn.classList.remove("hidden");
    // su una banana già (rifiutata e qui di nuovo) il normale Delega la ridelega già come banana
    delegaBananaBtn.classList.toggle("hidden", node.ticket_owner_id != null);
    fieldAssegnato.value = node.assegnato || "";
    fieldAssegnatoInterna.value = "";
    populateInternaSelect();
    // la delega esterna è solo un promemoria personale ("aspetto un input esterno"), non
    // un'interazione con un altro utente: si ritira in ogni momento, anche a task chiuso
    // (il bottone sta fuori dal blocco di applyAssegnazioneRules, che lo disattiverebbe)
    ritiraEsternaBtn.classList.toggle("hidden", !node.assegnato);
    // i valori dei campi sono appena stati ripopolati: il disabled del bottone Delega
    // (che dipende anche da loro, non solo da EX/DL) va ricalcolato di conseguenza
    applyOpenTaskRules();
  }
}

// nodo nuovo: crea e delega in un colpo solo. Se la delega non riesce il task esiste già, e
// un secondo tentativo dalla stessa finestra ne creerebbe un altro: si riapre in modifica
async function createAndDelegate(delegation) {
  const { id } = await createTask({ ...buildPayload(), assegnato: null, parent_id: creatingParentId });
  try {
    await delegateTask(id, delegation);
  } catch (err) {
    alert(`Il task è stato creato ma non delegato: ${err.message}`);
    await reload();
    const created = state.tasks.find((t) => t.id === id);
    if (created) await openEditModal(created);
    else closeModal();
    return;
  }
  closeModal();
  afterSaveCallback();
}

async function delegateFromModal(asTicket) {
  if (mode === "create" && !form.reportValidity()) return;
  const executorUsername = fieldAssegnatoInterna.value || null;
  const externalName = fieldAssegnato.value.trim() || null;
  if (executorUsername && externalName) {
    alert("Compila solo uno dei due campi (Interna o Esterna)");
    return;
  }
  const delegation = { executor_username: executorUsername, external_name: externalName, as_ticket: asTicket };
  try {
    if (mode === "create") {
      await createAndDelegate(delegation);
      return;
    }
    // Delega vale anche come Salva: le modifiche fatte nel form (titolo, date, descrizione...)
    // partono con la delega, senza dover premere prima Salva
    await updateTask(editingId, buildPayload());
    await delegateTask(editingId, delegation);
    closeModal();
    afterSaveCallback();
  } catch (err) {
    alert(err.message);
  }
}

delegaBtn.addEventListener("click", () => delegateFromModal(false));
delegaBananaBtn.addEventListener("click", () => delegateFromModal(true));

ritiraEsternaBtn.addEventListener("click", async () => {
  if (editingId === null) return;
  try {
    // come Delega, vale anche come Salva: le altre modifiche del form non vanno perse
    await updateTask(editingId, buildPayload());
    await delegateTask(editingId, { executor_username: null, external_name: null });
    closeModal();
    afterSaveCallback();
  } catch (err) {
    alert(err.message);
  }
});

acceptDelegationBtn.addEventListener("click", async () => {
  if (editingId === null) return;
  try {
    await acceptDelegation(editingId);
    refreshNotifications(); // la decisione presa rende letto il suo avviso
    closeModal();
    afterSaveCallback();
  } catch (err) {
    alert(err.message);
  }
});

acceptAsTicketBtn.addEventListener("click", async () => {
  if (editingId === null) return;
  // irreversibile (nessun "ripensamento" previsto): un solo popup di conferma
  const ok = await showConfirmDialog(
    "La delega verrà accettata come banana: per il committente resta dov'è nel suo albero, "
    + "tu potrai sistemarla dove vuoi nel tuo trascinandola. Confermi?"
  );
  if (!ok) return;
  try {
    await acceptDelegationAsTicket(editingId);
    refreshNotifications(); // la decisione presa rende letto il suo avviso
    closeModal();
    afterSaveCallback();
  } catch (err) {
    alert(err.message);
  }
});

declineDelegationBtn.addEventListener("click", async () => {
  if (editingId === null) return;
  try {
    await declineDelegation(editingId);
    refreshNotifications(); // la decisione presa rende letto il suo avviso
    closeModal();
    afterSaveCallback();
  } catch (err) {
    alert(err.message);
  }
});

cancelDelegationBtn.addEventListener("click", async () => {
  if (editingId === null) return;
  if (cancelDelegationMode === "withdraw") {
    const ok = await showConfirmDialog(
      "La delega non è ancora stata accettata: il task torna una tua attività normale, al suo "
      + "posto, e scompare a chi l'aveva ricevuto. Confermi?"
    );
    if (!ok) return;
    try {
      await withdrawDelegation(editingId);
      closeModal();
      afterSaveCallback();
    } catch (err) {
      alert(err.message);
    }
    return;
  }
  const ok = await showConfirmDialog(
    "L'esecutore verrà avvisato che il lavoro non è più necessario. Il task sparirà dal tuo "
    + "albero e resterà a lui come attività personale. Confermi?"
  );
  if (!ok) return;
  try {
    await cancelDelegation(editingId);
    closeModal();
    afterSaveCallback();
  } catch (err) {
    alert(err.message);
  }
});

confirmCompletionBtn.addEventListener("click", async () => {
  if (editingId === null) return;
  try {
    await confirmCompletion(editingId);
    refreshNotifications(); // la decisione presa rende letto il suo avviso
    closeModal();
    afterSaveCallback();
  } catch (err) {
    alert(err.message);
  }
});

rejectCompletionBtn.addEventListener("click", async () => {
  if (editingId === null) return;
  try {
    await rejectCompletion(editingId);
    refreshNotifications(); // la decisione presa rende letto il suo avviso
    closeModal();
    afterSaveCallback();
  } catch (err) {
    alert(err.message);
  }
});

// stesso pattern di updateLabelVisibility/fieldLabel per una foglia: mostra il riquadro
// Status solo quando il ramo è marcato Chiuso — nessuna chiamata di rete qui, è un campo
// come un altro, si salva col Salva generale del modale (submitForm)
function updateBranchLabelVisibility() {
  fieldBranchStatusClosedWrapper.classList.toggle("hidden", fieldBranchLabel.value !== "CHIUSO");
}
fieldBranchLabel.addEventListener("change", updateBranchLabelVisibility);

// ---------------------------------------------------------------------------
// Selettore dipendenze (ad albero, foglie e rami selezionabili, espandibile/collassabile)
// ---------------------------------------------------------------------------

function getAncestorIds(nodeId) {
  const ids = [];
  let current = state.tasks.find((t) => t.id === nodeId);
  while (current && current.parent_id !== null) {
    ids.push(current.parent_id);
    current = state.tasks.find((t) => t.id === current.parent_id);
  }
  return ids;
}

// nodo stesso + tutti i discendenti che a loro volta hanno figli (stessa logica del
// bottone ⊕/⊖ "espandi/collassa tutti i discendenti" già in vista Albero)
function collectSubtreeBranchIds(node) {
  if (node.children.length === 0) return [];
  const ids = [node.id];
  node.children.forEach((child) => {
    ids.push(...collectSubtreeBranchIds(child));
  });
  return ids;
}

function pickerBranchToggleAllButton(node) {
  const branchIds = collectSubtreeBranchIds(node);
  const allExpanded = branchIds.every((id) => pickerExpandedIds.has(id));

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "branch-toggle-btn";
  btn.textContent = allExpanded ? "⊖" : "⊕";
  btn.title = allExpanded ? "Collassa tutti i discendenti" : "Espandi tutti i discendenti";
  btn.onclick = () => {
    if (allExpanded) branchIds.forEach((id) => pickerExpandedIds.delete(id));
    else branchIds.forEach((id) => pickerExpandedIds.add(id));
    renderPickerTree();
  };
  return btn;
}

let currentPickerExcludedIds = new Set();
let pickerExpandedIds = new Set();

function renderPickerNode(node, excludedIds, container) {
  const li = document.createElement("li");
  const row = document.createElement("div");
  row.className = "picker-row";

  const hasChildren = node.children.length > 0;
  if (hasChildren) {
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "picker-toggle-btn";
    const expanded = pickerExpandedIds.has(node.id);
    toggle.textContent = expanded ? "▼" : "▶";
    toggle.onclick = () => {
      if (pickerExpandedIds.has(node.id)) pickerExpandedIds.delete(node.id);
      else pickerExpandedIds.add(node.id);
      renderPickerTree();
    };
    row.appendChild(toggle);
    row.appendChild(pickerBranchToggleAllButton(node));
  } else {
    const spacer = document.createElement("span");
    spacer.className = "picker-toggle-spacer";
    row.appendChild(spacer);
  }

  const label = document.createElement("label");
  if (hasChildren) label.classList.add("picker-branch-label");
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.disabled = excludedIds.has(node.id);
  checkbox.checked = selectedDependencyIds.has(node.id);
  checkbox.onchange = () => {
    if (checkbox.checked) selectedDependencyIds.add(node.id);
    else selectedDependencyIds.delete(node.id);
  };
  label.appendChild(checkbox);
  label.appendChild(document.createTextNode(" " + node.title));
  row.appendChild(label);

  li.appendChild(row);

  if (hasChildren && pickerExpandedIds.has(node.id)) {
    const ul = document.createElement("ul");
    node.children.forEach((c) => renderPickerNode(c, excludedIds, ul));
    li.appendChild(ul);
  }
  container.appendChild(li);
}

function renderPickerTree() {
  pickerTreeEl.innerHTML = "";
  const ul = document.createElement("ul");
  ul.className = "picker-tree-root";
  buildTree(state.tasks).forEach((n) => renderPickerNode(n, currentPickerExcludedIds, ul));
  pickerTreeEl.appendChild(ul);
}

function openDependencyPicker() {
  pickerSnapshotIds = new Set(selectedDependencyIds);
  currentPickerExcludedIds = new Set(
    editingId === null ? [] : [editingId, ...getDescendantIds(editingId), ...getAncestorIds(editingId)]
  );
  // tutto collassato all'apertura, espandibile a piacere (anche tutto insieme, per
  // ramo, col bottone ⊕/⊖)
  pickerExpandedIds = new Set();

  renderPickerTree();
  pickerOverlay.classList.remove("hidden");
}

dependenciesPickerBtn.addEventListener("click", openDependencyPicker);
dependenciesPickerRemote.addEventListener("click", openDependencyPicker);
dependenciesPickerRemote.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    openDependencyPicker();
  }
});
pickerConfirmBtn.addEventListener("click", async () => {
  pickerOverlay.classList.add("hidden");
  if (dependencyRemoveMode === "remote") {
    // committente: il form non si salva, le differenze vanno subito sul server
    const added = [...selectedDependencyIds].filter((id) => !pickerSnapshotIds.has(id));
    const removed = [...pickerSnapshotIds].filter((id) => !selectedDependencyIds.has(id));
    try {
      for (const id of added) await addDependency(editingId, id);
      for (const id of removed) await removeDependency(editingId, id);
    } catch (err) {
      alert(err.message);
      selectedDependencyIds = new Set(pickerSnapshotIds);
    }
    afterSaveCallback();
  }
  updateDependenciesSummary();
  applyOpenTaskRules();
});
pickerCancelBtn.addEventListener("click", () => {
  pickerOverlay.classList.add("hidden");
  selectedDependencyIds = new Set(pickerSnapshotIds);
});

// ---------------------------------------------------------------------------
// Apertura / chiusura / submit
// ---------------------------------------------------------------------------

// contatore della Descrizione: il maxlength del <textarea> blocca la digitazione e taglia
// un incolla senza dire nulla, che sembrava un campo bloccato. pastedTruncated resta vero
// finché il testo non scende sotto il limite (o si riapre il modale)
let descriptionPasteTruncated = false;

function updateDescriptionCounter() {
  const max = fieldDescription.maxLength;
  const len = fieldDescription.value.length;
  if (len < max) descriptionPasteTruncated = false;
  let text = `${len}/${max}`;
  if (descriptionPasteTruncated) text += " — testo incollato tagliato al limite";
  else if (len >= max) text += " — limite raggiunto";
  fieldDescriptionCounter.textContent = text;
  fieldDescriptionCounter.classList.toggle("char-counter--full", len >= max);
}

function resetDescriptionCounter() {
  descriptionPasteTruncated = false;
  updateDescriptionCounter();
}

// la Descrizione è sempre alta quanto il suo testo, e la finestra cresce con lei (oltre lo
// schermo scorre la finestra, non il campo). Va misurata a finestra già visibile
function fitDescription() {
  fieldDescription.style.height = "auto";
  const borders = fieldDescription.offsetHeight - fieldDescription.clientHeight;
  // +1: con lo zoom le altezze sono frazionarie e scrollHeight è arrotondato
  fieldDescription.style.height = `${fieldDescription.scrollHeight + borders + 1}px`;
}

function showModal() {
  overlay.classList.remove("hidden");
  fitDescription();
  fieldTitle.focus();
}

export function initModal(onSaved) {
  afterSaveCallback = onSaved;

  fieldDescription.addEventListener("input", () => {
    updateDescriptionCounter();
    fitDescription();
  });
  window.addEventListener("resize", () => {
    if (!overlay.classList.contains("hidden")) fitDescription();
  });
  fieldDescription.addEventListener("paste", (e) => {
    const pasted = e.clipboardData?.getData("text") ?? "";
    // il browser normalizza i \r\n incollati in \n: contare come lui
    const pastedLen = pasted.replace(/\r\n?/g, "\n").length;
    const selected = fieldDescription.selectionEnd - fieldDescription.selectionStart;
    const room = fieldDescription.maxLength - (fieldDescription.value.length - selected);
    descriptionPasteTruncated = pastedLen > room;
    // l'evento input che segue l'incolla aggiorna il testo del contatore
  });

  cancelBtn.addEventListener("click", closeModal);
  // chiude solo se sia il mousedown che il click sono partiti sullo sfondo:
  // altrimenti selezionare del testo trascinando il mouse fuori dal box
  // (es. dalla descrizione) chiuderebbe la finestra a metà modifica
  let mouseDownOnBackdrop = false;
  overlay.addEventListener("mousedown", (e) => {
    mouseDownOnBackdrop = e.target === overlay;
  });
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay && mouseDownOnBackdrop) closeModal();
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    submitForm();
  });
}

export function openCreateModal(parentId) {
  closeNotifications();
  mode = "create";
  creatingParentId = parentId;
  editingId = null;
  editingIsLeaf = true; // un nodo nuovo è sempre una foglia
  selectedDependencyIds = new Set();
  externalDependencies = new Map();
  dependencyRemoveMode = "local";
  dependenciesPickerBtn.classList.remove("hidden");
  dependenciesPickerRemote.classList.add("hidden");

  titleEl.textContent = parentId === null ? "Nuovo progetto" : "Nuova sotto-attività";
  form.reset();
  // il primo figlio di una foglia eredita le date del padre (che da qui in poi sono il
  // rollup dei figli): già scritte nel form, così si vedono e si possono cambiare
  const parent = state.tasks.find((t) => t.id === parentId);
  if (parent && isLeaf(parent)) {
    fieldExecutionDate.value = parent.execution_date || "";
    fieldDeadline.value = parent.deadline || "";
  }
  nodeFieldset.disabled = false;
  modalSubmit.classList.remove("hidden");
  applyAssegnazioneCreateMode();
  fieldLabelWrapper.classList.remove("hidden");
  fieldLabel.value = "APERTO";
  fieldLabel.disabled = false;
  updateDependenciesSummary();
  updateLabelVisibility(null);
  fieldDatesEditableRow.classList.remove("hidden");
  fieldDatesComputedWrapper.classList.add("hidden");
  fieldEstimatedEditableRow.classList.remove("hidden");
  fieldEstimatedComputedWrapper.classList.add("hidden");
  // come lo Status appena sotto (updateLabelVisibility): un nodo non ancora salvato non ha
  // ancora un carico di lavoro calcolato, non semplicemente "assente" come "—" implicherebbe
  fieldCaricoLavoro.textContent = "(calcolato al salvataggio)";
  updateProjectCodeVisibility(null, parentId === null);
  applyCompletionLock(false); // un nodo nuovo non può essere in questo stato
  resetDescriptionCounter();
  checklistWrapper.classList.add("hidden"); // serve un nodo già esistente
  fieldFocusWrapper.classList.add("hidden"); // idem: il focus si attiva solo su un nodo esistente
  fieldBranchCloseRow.classList.add("hidden"); // idem: serve un ramo già esistente con figli

  showModal();
}

// canale di delega "ticket": una foglia senza casa nell'albero del committente (parent_id
// sempre null), creata e delegata in un solo passaggio — vedi applyAssegnazioneTicketCreateMode
// e il ramo mode === "create-ticket" in submitForm
// parentId: banana agganciata nuova sotto un nodo. Oggi nessuna voce dell'interfaccia lo
// passa (la voce "Lancia una banana qui" è stata sostituita da "Delega come banana" su una
// foglia esistente), ma il backend la supporta ancora
export function openCreateTicketModal(parentId = null) {
  closeNotifications();
  mode = "create-ticket";
  creatingParentId = parentId;
  editingId = null;
  editingIsLeaf = true;
  selectedDependencyIds = new Set();
  externalDependencies = new Map();
  dependencyRemoveMode = "local";
  dependenciesPickerBtn.classList.remove("hidden");
  dependenciesPickerRemote.classList.add("hidden");

  titleEl.textContent = "Lancia una banana";
  form.reset();
  nodeFieldset.disabled = false;
  modalSubmit.classList.remove("hidden");
  applyAssegnazioneTicketCreateMode();
  fieldLabelWrapper.classList.remove("hidden");
  fieldLabel.value = "APERTO";
  fieldLabel.disabled = false;
  updateDependenciesSummary();
  updateLabelVisibility(null);
  fieldDatesEditableRow.classList.remove("hidden");
  fieldDatesComputedWrapper.classList.add("hidden");
  fieldEstimatedEditableRow.classList.remove("hidden");
  fieldEstimatedComputedWrapper.classList.add("hidden");
  fieldCaricoLavoro.textContent = "(calcolato al salvataggio)";
  // un ticket non ha mai un proprio codice progetto impostato dal committente (è
  // l'esecutore, se lo incorpora in un progetto codificato, a determinarlo — vedi
  // effective_project_code in app.py): riga sempre nascosta, a differenza di "+ Progetto"
  updateProjectCodeVisibility(null, false);
  applyCompletionLock(false);
  resetDescriptionCounter();
  checklistWrapper.classList.add("hidden");
  fieldFocusWrapper.classList.add("hidden");
  fieldBranchCloseRow.classList.add("hidden");

  showModal();
}

function parseProjectCode(code) {
  const match = code ? /^(\d{3})-20(\d{2})$/.exec(code) : null;
  return { number: match ? match[1] : "", year: match ? match[2] : "" };
}

// il codice progetto esiste solo sui nodi radice (parent_id nullo): per chiunque altro la
// riga resta nascosta. Su una radice, solo gli utenti autorizzati (state.currentUser.
// can_set_project_code, arrivato da /login o /me) vedono i due campi editabili — gli altri
// vedono il valore in sola lettura, stesso trattamento "computed-status" già usato per
// date/tempo stimato di un ramo
function updateProjectCodeVisibility(node, isRoot) {
  // task ricevuto da un collega: il codice è quello del progetto del committente, in sola
  // lettura (lo decide solo lui)
  if (node && node.executor_user_id != null && node.executor_user_id === state.currentUser?.id) {
    fieldProjectCodeRow.classList.toggle("hidden", !node.effective_project_code);
    fieldProjectCodeEditableWrapper.classList.add("hidden");
    fieldProjectCodeReadonlyWrapper.classList.remove("hidden");
    fieldProjectCodeReadonly.textContent = node.effective_project_code || "—";
    return;
  }
  fieldProjectCodeRow.classList.toggle("hidden", !isRoot);
  if (!isRoot) {
    // senza questo, la visibilità lasciata da un nodo radice aperto in precedenza resta
    // scritta sull'elemento (solo il contenitore .form-row viene nascosto): submitForm
    // controlla proprio questa classe per decidere se includere project_code nel payload,
    // e lo farebbe anche per un task non radice, causando il 409 "solo su un progetto radice"
    fieldProjectCodeEditableWrapper.classList.add("hidden");
    fieldProjectCodeReadonlyWrapper.classList.add("hidden");
    return;
  }

  const authorized = !!(state.currentUser && state.currentUser.can_set_project_code);
  fieldProjectCodeEditableWrapper.classList.toggle("hidden", !authorized);
  fieldProjectCodeReadonlyWrapper.classList.toggle("hidden", authorized);

  const code = node ? node.project_code || null : null;
  if (authorized) {
    const { number, year } = parseProjectCode(code);
    fieldProjectCodeNumber.value = number;
    fieldProjectCodeYear.value = year;
  } else {
    fieldProjectCodeReadonly.textContent = code || "—";
  }
}

// campi la cui visibilità/valore dipendono dal tipo di nodo (foglia o ramo): vanno
// ri-applicati non solo all'apertura ma anche se il tipo cambia a modale già aperto
// (es. trasformando una voce della checklist, la foglia diventa ramo)
function applyNodeTypeFields(node) {
  const leaf = isLeaf(node);
  editingIsLeaf = leaf;
  fieldLabelWrapper.classList.toggle("hidden", !leaf);
  fieldLabel.disabled = !leaf;
  fieldLabel.value = leaf ? node.label || "APERTO" : "APERTO";
  fieldStatus.value = leaf && node.label === "CHIUSO" ? node.status || "" : "";
  updateLabelVisibility(node);

  // le date di un ramo sono il rollup automatico dei figli: non modificabili a mano
  fieldDatesEditableRow.classList.toggle("hidden", !leaf);
  fieldDatesComputedWrapper.classList.toggle("hidden", leaf);
  if (!leaf) {
    fieldDatesComputed.textContent =
      node.execution_date && node.deadline ? `${node.execution_date} → ${node.deadline}` : "—";
  }

  // il tempo stimato di un ramo è la somma (calcolata lato server) delle foglie
  // discendenti attive: mai memorizzato su un ramo, non modificabile a mano
  fieldEstimatedEditableRow.classList.toggle("hidden", !leaf);
  fieldEstimatedComputedWrapper.classList.toggle("hidden", leaf);
  if (leaf) {
    const { days, hours } = splitEstimatedDays(node.estimated_days);
    fieldEstimatedDaysPart.value = days || "";
    fieldEstimatedHoursPart.value = hours || "";
    fieldCaricoLavoro.textContent = formatCaricoLavoro(node.carico_lavoro);
  } else {
    fieldEstimatedComputed.textContent = formatEstimatedDays(node.estimated_days);
    fieldCaricoLavoroBranch.textContent = formatCaricoLavoro(node.carico_lavoro);
  }

  updateProjectCodeVisibility(node, node.parent_id === null);

  // il focus è consentito solo su una foglia APERTA, come nel menu contestuale dell'albero
  fieldFocus.checked = !!node.focus;
  fieldFocus.disabled = !leaf || node.label === "CHIUSO";

  // "Stato del ramo" (chiude/riapre in blocco la visibilità in Foglie dei figli, senza
  // toccarli): solo per l'owner, solo su un ramo vero (mai su una foglia, che ha il suo
  // proprio Stato del task più sopra)
  const isOwnerOfNode = node.owner_id === state.currentUser?.id;
  fieldBranchCloseRow.classList.toggle("hidden", leaf || !isOwnerOfNode);
  if (!leaf && isOwnerOfNode) {
    fieldBranchLabel.value = node.branch_closed_status ? "CHIUSO" : "APERTO";
    if (node.branch_closed_status) fieldBranchStatus.value = node.branch_closed_status;
    updateBranchLabelVisibility();
  }
}

// un task delegato completato E già confermato dal committente non è più modificabile
// nemmeno dall'esecutore (stesso divieto imposto lato server in update_task): resta
// editabile solo "Stato del task"/Status, per poterlo comunque riaprire. Disabilita i
// singoli controlli invece di tutto il <fieldset> (come si fa per il committente) perché
// qui, a differenza sua, un paio di campi devono restare attivi — e un <fieldset disabled>
// non è selettivamente riabilitabile su un suo discendente
function applyCompletionLock(locked) {
  nodeFieldset.querySelectorAll("input, textarea, select, button").forEach((el) => {
    if (["field-label", "field-status", "field-branch-label", "field-branch-status"].includes(el.id)) return;
    el.disabled = locked;
  });
  if (!locked) applyAssegnazioneRules();
}

// la checklist esiste solo sulle foglie: se una trasformazione in-modale fa
// diventare il nodo un ramo, la sezione va nascosta senza dover richiudere il modale
function updateChecklistVisibility(node, isOwner = true) {
  if (isLeaf(node) && isOwner) {
    checklistWrapper.classList.remove("hidden");
    renderChecklist(checklistContainer, node.id, async () => {
      await afterSaveCallback();
      const fresh = state.tasks.find((t) => t.id === node.id);
      if (fresh) {
        applyNodeTypeFields(fresh);
        updateChecklistVisibility(fresh);
      }
    });
  } else {
    checklistWrapper.classList.add("hidden");
    checklistContainer.innerHTML = "";
  }
}

export async function openEditModal(node) {
  closeNotifications();
  mode = "edit";
  editingId = node.id;
  const isOwner = node.owner_id === state.currentUser?.id;

  // per un ramo, ricalcola dal basso il rollup di tutto il sottoalbero prima di mostrare
  // "Date (calcolate automaticamente dai figli)": auto-guarigione contro eventuali derive,
  // non solo l'aggiornamento incrementale già garantito a ogni singola modifica. Per una
  // foglia non serve (le sue date sono sue, non un rollup) e si evita il giro di rete.
  // Solo l'owner può richiamarla (route owner-gated): per il committente in sola lettura
  // si salterebbe comunque con un errore silenzioso, quindi va condizionata qui.
  let fresh = node;
  if (node.children_count > 0 && isOwner) {
    try {
      await recomputeRollup(node.id);
      await reload();
      fresh = state.tasks.find((t) => t.id === node.id) || node;
    } catch (err) {
      alert(err.message);
    }
  }

  // avviso di annullamento per l'esecutore: si spegne all'apertura,
  // ma il testo resta visibile in questa apertura (copiato prima del reload)
  let cancelNoticeUsername = null;
  if (isOwner && fresh.cancel_notice_username) {
    cancelNoticeUsername = fresh.cancel_notice_username;
    try {
      await ackCancelNotice(fresh.id);
      await reload();
      fresh = state.tasks.find((t) => t.id === fresh.id) || fresh;
    } catch (err) {
      // silenzioso: non deve impedire l'apertura del modale
    }
  }

  selectedDependencyIds = new Set(fresh.dependency_ids || []);
  externalDependencies = new Map((fresh.external_dependencies || []).map((e) => [e.id, e]));
  dependencyRemoveMode = isOwner
    ? "local"
    : fresh.committente_user_id === state.currentUser?.id ? "remote" : null;
  // aggiungere: il committente solo su una foglia delegata ancora aperta (add_dependency)
  const canAddRemote = dependencyRemoveMode === "remote" && isLeaf(fresh) && fresh.label === "APERTO";
  dependenciesPickerRemote.classList.toggle("hidden", !canAddRemote);
  dependenciesPickerBtn.classList.toggle("hidden", dependencyRemoveMode === "remote");

  titleEl.textContent = "Configura nodo";
  fieldTitle.value = fresh.title || "";
  fieldDescription.value = fresh.description || "";
  resetDescriptionCounter();
  fieldDeadline.value = fresh.deadline || "";
  fieldExecutionDate.value = fresh.execution_date || "";
  updateDependenciesSummary();
  fieldFocusWrapper.classList.remove("hidden");

  applyNodeTypeFields(fresh);
  applyAssegnazioneSection(
    cancelNoticeUsername ? { ...fresh, cancel_notice_username: cancelNoticeUsername } : fresh, isOwner
  );

  const isCompletionLocked = isOwner
    && fresh.executor_user_id != null
    && (fresh.completion_decision === "confermato"
      || (fresh.label === "CHIUSO" && fresh.status === STATUS_COMPLETATO && !fresh.completion_pending));
  applyCompletionLock(isCompletionLocked);
  updateChecklistVisibility(fresh, isOwner && !isCompletionLocked);

  nodeFieldset.disabled = !isOwner;
  modalSubmit.classList.toggle("hidden", !isOwner);

  showModal();
}

function closeModal() {
  overlay.classList.add("hidden");
  form.reset();
}

// il payload del Salva, usato anche da Delega (che salva prima le modifiche del form)
function buildPayload() {
  const payload = {
    title: fieldTitle.value.trim(),
    description: fieldDescription.value.trim() || null,
  };

  // le date e il tempo stimato di un ramo sono calcolati automaticamente dai figli: non
  // fanno parte del payload (il backend li rifiuterebbe comunque se un nodo con figli
  // provasse a impostarli)
  if (editingIsLeaf) {
    payload.deadline = fieldDeadline.value || null;
    payload.execution_date = fieldExecutionDate.value || null;
    payload.estimated_days = combineEstimatedDays(fieldEstimatedDaysPart.value, fieldEstimatedHoursPart.value);
  }

  // solo su un nodo radice e solo per un utente autorizzato il campo è editabile (vedi
  // updateProjectCodeVisibility) — altrimenti non fa parte del payload, il valore esistente
  // resta invariato
  if (!fieldProjectCodeEditableWrapper.classList.contains("hidden")) {
    const number = fieldProjectCodeNumber.value.trim();
    const year = fieldProjectCodeYear.value.trim();
    payload.project_code = number || year ? `${number}-20${year}` : null;
  }

  if (!fieldLabelWrapper.classList.contains("hidden")) {
    payload.label = fieldLabel.value;
    if (fieldLabel.value === "APERTO") {
      // in modifica, l'assegnazione (interna o esterna) passa dal bottone "Delega"
      // dedicato, non dal Salva generale — qui resta solo per la creazione
      if (mode === "create") {
        payload.assegnato = fieldAssegnato.value.trim() || null;
      }
      payload.dependency_ids = [...selectedDependencyIds];
    } else {
      // chiudendo un task manteniamo assegnato/dipendenze così com'erano
      // (tornano operativi se il task viene riaperto in seguito)
      payload.status = fieldStatus.value ? Number(fieldStatus.value) : null;
    }
  }

  // "Stato del ramo": mutuamente esclusivo col blocco sopra (o è una foglia, o è un ramo)
  if (!fieldBranchCloseRow.classList.contains("hidden")) {
    payload.branch_closed_status = fieldBranchLabel.value === "CHIUSO" ? Number(fieldBranchStatus.value) : null;
  }
  return payload;
}

async function submitForm() {
  const payload = buildPayload();

  if (mode === "create-ticket") {
    // niente delega esterna per un ticket, vedi applyAssegnazioneTicketCreateMode
    const executorUsername = fieldAssegnatoInterna.value || null;
    if (!executorUsername) {
      alert("Scegli un esecutore");
      return;
    }
    // delegateTask richiede una deadline già impostata (app.py): controllarlo qui, prima
    // di creare il task, evita di lasciare orfana una foglia creata-ma-non-delegata se il
    // secondo passo fallisse per questo motivo
    if (!payload.deadline) {
      alert("Serve una deadline per lanciare una banana");
      return;
    }
    try {
      payload.parent_id = creatingParentId;
      payload.is_ticket = true;
      const created = await createTask(payload);
      await delegateTask(created.id, { executor_username: executorUsername, external_name: null });
      closeModal();
      afterSaveCallback();
    } catch (err) {
      alert(err.message);
    }
    return;
  }

  // esecutore interno scelto ma Salva al posto di Delega: come per il nome esterno, che in
  // creazione parte col Salva, la scelta non va persa in silenzio
  if (mode === "create" && fieldAssegnatoInterna.value && !fieldAssegnatoInterna.disabled) {
    await delegateFromModal(false);
    return;
  }

  try {
    if (mode === "create") {
      payload.parent_id = creatingParentId;
      await createTask(payload);
    } else {
      await updateTask(editingId, payload);
    }
    closeModal();
    afterSaveCallback();
  } catch (err) {
    alert(err.message);
  }
}
