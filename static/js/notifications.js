// Centro notifiche: il bottone col nome utente (pallino rosso col numero di quelle da leggere) apre
// una tendina con lo storico delle notifiche, dalla più recente. Cliccando un messaggio lo si
// segna come letto e si salta al task, con la tendina che resta aperta. Si chiude solo
// ricliccando il nome, cambiando vista, aprendo la Configurazione o il Gantt.
// Gli avvisi che aspettano una decisione (decision_pending: delega da accettare, completamento
// da confermare) restano da leggere finché non viene presa; dopo un giorno diventano rossi.
import { state, reload } from "./state.js";
import { fetchNotifications, markNotificationRead, markNotificationsReadUpTo } from "./api.js";
import { byId, isSolitaryTicketOfMine } from "./utils.js";
import { jumpToTree, jumpToTicket, openChat } from "./navigate.js";

const POLL_INTERVAL_MS = 60000; // chi lascia Leaf aperto vede comparire il pallino da solo
const MIN_CLICK_INTERVAL_MS = 5000;

const button = document.getElementById("user-btn");
const unreadDot = document.getElementById("user-unread-dot");
const panel = document.getElementById("notifications-panel");
const list = document.getElementById("notifications-list");
const readAllBtn = document.getElementById("notifications-read-all");

let data = { unread: 0, items: [] };
let lastFetchAt = 0;
let requestSeq = 0; // scarta le risposte arrivate fuori ordine, come reload() in state.js
let viewWhenOpened = null;
let jumping = false;

function isOpen() {
  return !panel.classList.contains("hidden");
}

// "2026-12-23 14:05:09" -> "23/12/26 14:05"
function formatDate(value) {
  const [day, time] = value.split(" ");
  const [y, m, d] = day.split("-");
  return `${d}/${m}/${y.slice(2)} ${time.slice(0, 5)}`;
}

function cell(className, text) {
  const span = document.createElement("span");
  span.className = className;
  span.textContent = text;
  return span;
}

const DECISION_HINTS = {
  delega_ricevuta: "accetta o rifiuta la delega",
  attivita_completata: "conferma o rifiuta il completamento",
};

function renderList() {
  const scrollTop = list.scrollTop;
  list.innerHTML = "";
  if (data.items.length === 0) {
    list.appendChild(cell("notifications-empty", "Nessuna notifica."));
  }
  data.items.forEach((item) => {
    const row = document.createElement("div");
    row.className = "notification-row";
    row.classList.toggle("unread", !item.is_read);
    row.classList.toggle("overdue", !!item.decision_overdue);

    const dotSlot = cell("notification-dot-slot", "");
    if (!item.is_read) {
      const dot = cell("notification-dot", "");
      dot.title = item.decision_pending ? "Aspetta una tua decisione" : "Da leggere";
      dotSlot.appendChild(dot);
    }

    const message = document.createElement("button");
    message.type = "button";
    message.className = "notification-message";
    message.classList.toggle("unavailable", !item.task_available);
    message.textContent = item.message;
    message.title = item.task_available
      ? `«${item.task_title}»: clic per vederlo`
      : `«${item.task_title}»: non è più tra le tue attività`;
    if (item.decision_pending) {
      message.title += `. Resta da leggere finché non decidi: ${DECISION_HINTS[item.type]} nella Configurazione`;
    }
    message.onclick = () => openNotification(item);

    const sender = cell("notification-sender", item.sender_username);
    sender.title = item.sender_username;
    const project = cell("notification-project", item.project_title);
    project.title = item.project_title;

    row.append(dotSlot, cell("notification-date", formatDate(item.created_at)), sender, message, project);
    list.appendChild(row);
  });
  list.scrollTop = scrollTop;
}

function render() {
  unreadDot.classList.toggle("hidden", data.unread === 0);
  unreadDot.textContent = data.unread > 99 ? "99+" : data.unread;
  button.title = data.unread === 0 ? "Notifiche" : `Notifiche: ${data.unread} da leggere`;
  // quelle in attesa di una decisione non si possono segnare come lette
  readAllBtn.disabled = data.unread <= data.items.filter((item) => item.decision_pending).length;
  if (isOpen()) renderList();
}

export async function refreshNotifications() {
  if (!state.currentUser) return;
  lastFetchAt = Date.now();
  const seq = ++requestSeq;
  try {
    const fresh = await fetchNotifications();
    if (seq !== requestSeq) return;
    const changed = JSON.stringify(fresh) !== JSON.stringify(data);
    data = fresh;
    if (changed) render();
  } catch (e) {
    // in background: rete assente o sessione scaduta non devono disturbare
  }
}

async function openNotification(item) {
  jumping = true;
  try {
    if (!item.is_read && !item.decision_pending) {
      await markNotificationRead(item.id);
      await refreshNotifications();
    }
    if (!item.task_available) return;
    // il task può essere arrivato (es. una delega) dopo l'ultimo caricamento dei dati
    if (!state.tasks.some((t) => t.id === item.task_id)) await reload();
    const tasksById = byId(state.tasks);
    const node = tasksById[item.task_id];
    if (!node) return;
    if (item.type === "nota") openChat(node.id); // un nuovo messaggio: si apre anche la chat
    if (isSolitaryTicketOfMine(node, state.currentUser.id, tasksById)) {
      jumpToTicket(node.id); // non ha un posto nell'Albero di chi l'ha lanciata
    } else {
      state.searchText = ""; // un filtro di ricerca attivo potrebbe nasconderlo
      await jumpToTree(node.id);
    }
  } catch (err) {
    alert(err.message);
  } finally {
    jumping = false;
    viewWhenOpened = state.currentView;
  }
}

function openNotifications() {
  viewWhenOpened = state.currentView;
  panel.classList.remove("hidden");
  button.setAttribute("aria-expanded", "true");
  renderList();
  list.scrollTop = 0;
  refreshNotifications();
}

export function closeNotifications() {
  panel.classList.add("hidden");
  button.setAttribute("aria-expanded", "false");
}

// chiamata a ogni render: cambiare vista chiude la tendina, tranne quando il cambio è
// l'effetto del clic su una notifica
export function closeNotificationsOnViewChange() {
  if (isOpen() && !jumping && state.currentView !== viewWhenOpened) closeNotifications();
}

export function initNotifications() {
  button.addEventListener("click", () => {
    if (isOpen()) closeNotifications();
    else openNotifications();
  });
  readAllBtn.addEventListener("click", async () => {
    if (data.items.length === 0) return;
    try {
      await markNotificationsReadUpTo(data.items[0].id);
      await refreshNotifications();
    } catch (err) {
      alert(err.message);
    }
  });
  // stesso principio di auto_refresh.js, ma senza le sue esclusioni: aggiornare la tendina
  // non ridisegna la vista, quindi non può far perdere nulla all'utente
  document.addEventListener("click", () => {
    if (Date.now() - lastFetchAt >= MIN_CLICK_INTERVAL_MS) refreshNotifications();
  });
  setInterval(() => {
    if (!document.hidden) refreshNotifications();
  }, POLL_INTERVAL_MS);
}
