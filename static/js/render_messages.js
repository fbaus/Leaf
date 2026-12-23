// Pannello MESSAGGI (viste Albero e Banane): la chat di un nodo, a fumetti. Selezionando un
// ramo mostra invece l'elenco delle chat del suo sottoalbero; da lì si apre la singola chat.
//
// Il pannello viene ricostruito a ogni rerender: gli ultimi dati ricevuti restano in cache
// per ridisegnarlo subito, e la risposta del server lo aggiorna solo se è cambiato qualcosa.
import { state, rerender } from "./state.js";
import { byId, escapeHtml, matchesSearch, rootTitle } from "./utils.js";
import { fetchMessages, fetchChats, addMessage, updateMessage, deleteMessage, forwardMessage } from "./api.js";
import { jumpToTree, openChat } from "./navigate.js";
import { renderNoteText } from "./note_links.js";
import { restoreFocus } from "./focus.js";
import { showConfirmDialog } from "./confirm_dialog.js";

const COLLAPSED_HEIGHT = 320; // px, oltre questa altezza un messaggio si apre con "Mostra tutto"
const POLL_MS = 15000;
const COMPOSE_MAX_HEIGHT = 160;

const messagesCache = new Map(); // id nodo -> messaggi
const chatsCache = new Map(); // id ramo -> elenco chat
const drafts = new Map(); // id nodo -> { text, replyTo } non ancora inviati
const expandedMessageIds = new Set();
let editing = null; // { id, text } del messaggio in modifica
let searchOpen = false;
let searchText = "";
// posizione di scorrimento della chat aperta: in fondo finché l'utente non risale
let scroll = { nodeId: null, top: 0, atBottom: true };
let current = null; // { kind, nodeId, refresh } del contenuto mostrato, per l'aggiornamento periodico

export function isEditingMessage() {
  return editing !== null;
}

// ---------------------------------------------------------------------------
// Date
// ---------------------------------------------------------------------------

const dayOf = (createdAt) => createdAt.slice(0, 10);
const timeOf = (createdAt) => createdAt.slice(11, 16); // vuota per le note vecchie senza ora

function isoDay(date) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function formatDay(day) {
  const yesterday = new Date();
  yesterday.setDate(yesterday.getDate() - 1);
  if (day === isoDay(new Date())) return "Oggi";
  if (day === isoDay(yesterday)) return "Ieri";
  const [y, m, d] = day.split("-");
  return `${d}/${m}/${y}`;
}

// ---------------------------------------------------------------------------
// Piccoli costruttori
// ---------------------------------------------------------------------------

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function iconButton(className, symbol, title, onClick) {
  const btn = el("button", className, symbol);
  btn.type = "button";
  btn.title = title;
  btn.setAttribute("aria-label", title);
  btn.onclick = onClick;
  return btn;
}

const isMine = (message) => message.author_id === state.currentUser?.id;
const oneLine = (text) => text.replace(/\s+/g, " ").trim();

function autoGrow(textarea, max) {
  textarea.style.height = "auto";
  // scrollHeight non comprende i bordi
  const borders = textarea.offsetHeight - textarea.clientHeight;
  textarea.style.height = `${Math.min(textarea.scrollHeight + borders, max)}px`;
}

function showToast(text) {
  document.querySelector(".message-toast")?.remove();
  const toast = el("div", "message-toast", text);
  toast.setAttribute("role", "status");
  document.body.appendChild(toast);
  setTimeout(() => toast.remove(), 2500);
}

// ---------------------------------------------------------------------------
// Inoltra
// ---------------------------------------------------------------------------

function openForwardDialog(message) {
  const overlay = el("div", "confirm-overlay");
  const box = el("div", "confirm-box forward-box");
  box.appendChild(el("h3", "", "Inoltra a"));

  const search = el("input", "messages-search-box");
  search.type = "text";
  search.placeholder = "Cerca un nodo...";
  box.appendChild(search);

  const list = el("div", "forward-list");
  box.appendChild(list);

  const me = state.currentUser?.id;
  const tasksById = byId(state.tasks);
  // con "Vedi tutto" di un superuser ci sono anche nodi altrui, dove non può scrivere
  const targets = state.tasks
    .filter((t) => t.id !== message.task_id && (t.owner_id === me || t.committente_user_id === me))
    .sort((a, b) => a.title.localeCompare(b.title));

  const draw = () => {
    list.innerHTML = "";
    const text = search.value.trim();
    const visible = targets.filter((t) => !text || matchesSearch(t, text));
    visible.forEach((task) => {
      const row = el("button", "forward-row");
      row.type = "button";
      row.appendChild(el("span", "forward-title", task.title));
      const project = rootTitle(task, tasksById);
      if (project !== task.title) row.appendChild(el("span", "forward-project", project));
      row.onclick = async () => {
        row.disabled = true;
        try {
          await forwardMessage(message.id, task.id);
          overlay.remove();
          showToast(`Messaggio inoltrato a "${task.title}"`);
          refreshCurrent();
        } catch (err) {
          row.disabled = false;
          alert(err.message);
        }
      };
      list.appendChild(row);
    });
    if (visible.length === 0) list.appendChild(el("p", "messages-empty", "Nessun nodo trovato."));
  };
  search.oninput = draw;
  draw();

  const actions = el("div", "confirm-actions");
  const cancelBtn = el("button", "", "Annulla");
  cancelBtn.onclick = () => overlay.remove();
  actions.appendChild(cancelBtn);
  box.appendChild(actions);

  let mouseDownOnBackdrop = false;
  overlay.addEventListener("mousedown", (e) => {
    mouseDownOnBackdrop = e.target === overlay;
  });
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay && mouseDownOnBackdrop) overlay.remove();
  });
  overlay.addEventListener("keydown", (e) => {
    if (e.key === "Escape") overlay.remove();
  });

  overlay.appendChild(box);
  document.body.appendChild(overlay);
  search.focus();
}

// ---------------------------------------------------------------------------
// Chat di un nodo
// ---------------------------------------------------------------------------

function renderEditor(bubble, message, chat) {
  bubble.classList.add("editing");
  const textarea = el("textarea", "message-edit");
  textarea.value = editing.text;
  textarea.dataset.preserveFocusKey = "message-edit";
  textarea.oninput = () => {
    editing.text = textarea.value;
    autoGrow(textarea, 400);
  };

  const cancel = () => {
    editing = null;
    chat.draw();
  };
  const save = async () => {
    if (!textarea.value.trim()) return;
    try {
      await updateMessage(message.id, textarea.value);
      editing = null;
      await chat.refresh(true);
    } catch (err) {
      alert(err.message);
    }
  };
  textarea.onkeydown = (e) => {
    if (e.key === "Escape") cancel();
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      save();
    }
  };
  bubble.appendChild(textarea);

  const actions = el("div", "message-edit-actions");
  const cancelBtn = el("button", "", "Annulla");
  cancelBtn.onclick = cancel;
  const saveBtn = el("button", "", "Salva");
  saveBtn.onclick = save;
  actions.append(cancelBtn, saveBtn);
  bubble.appendChild(actions);
}

function renderToolbar(message, chat) {
  const bar = el("div", "message-toolbar");
  if (isMine(message)) {
    bar.appendChild(iconButton("", "✎", "Modifica", () => {
      editing = { id: message.id, text: message.text };
      chat.draw();
      const textarea = chat.listEl.querySelector(".message-edit");
      textarea.focus();
      textarea.setSelectionRange(textarea.value.length, textarea.value.length);
      textarea.scrollIntoView({ block: "nearest" });
    }));
  }
  bar.appendChild(iconButton("", "↩", "Rispondi", () => {
    chat.draft.replyTo = { id: message.id, author: message.author, text: message.text };
    chat.drawReplyBar();
    chat.textarea.focus();
  }));
  bar.appendChild(iconButton("", "↪", "Inoltra", () => openForwardDialog(message)));
  if (isMine(message)) {
    bar.appendChild(iconButton("message-delete-btn", "🗑", "Elimina", async () => {
      const preview = oneLine(message.text).slice(0, 80);
      if (!(await showConfirmDialog(`Eliminare questo messaggio?<br><em>${escapeHtml(preview)}</em>`))) return;
      try {
        await deleteMessage(message.id);
        await chat.refresh(true);
      } catch (err) {
        alert(err.message);
      }
    }));
  }
  return bar;
}

function renderQuote(reply, chat) {
  const quote = el("button", "message-quote");
  quote.type = "button";
  quote.title = "Vai al messaggio";
  quote.appendChild(el("b", "", reply.author));
  quote.appendChild(el("span", "", reply.deleted ? "Messaggio eliminato" : oneLine(reply.text)));
  quote.onclick = () => {
    const target = chat.listEl.querySelector(`[data-message-id="${reply.id}"]`);
    if (!target) return; // nascosto dalla ricerca in corso
    target.scrollIntoView({ block: "center" });
    target.classList.add("flash");
    setTimeout(() => target.classList.remove("flash"), 1500);
  };
  return quote;
}

function renderMessage(message, chat, needle) {
  const row = el("div", `message-row ${isMine(message) ? "mine" : "other"}`);
  row.dataset.messageId = message.id;

  const meta = [];
  if (!isMine(message)) meta.push(message.author);
  if (timeOf(message.created_at)) meta.push(timeOf(message.created_at));
  if (message.edited && !message.deleted) meta.push("modificato");
  row.appendChild(el("div", "message-meta", meta.join(" · ")));

  const bubble = el("div", "message-bubble");
  row.appendChild(bubble);

  if (message.deleted) {
    bubble.classList.add("deleted");
    bubble.textContent = "Messaggio eliminato";
    return row;
  }
  if (message.forwarded_from) {
    bubble.appendChild(el("div", "message-forwarded", `↪ Inoltrato da ${message.forwarded_from}`));
  }
  if (message.reply_to) bubble.appendChild(renderQuote(message.reply_to, chat));

  if (editing?.id === message.id) {
    renderEditor(bubble, message, chat);
    return row;
  }
  const text = el("div", "message-text");
  renderNoteText(text, message.text, needle);
  bubble.appendChild(text);
  bubble.appendChild(renderToolbar(message, chat));
  return row;
}

// da chiamare con la lista già nel documento: serve l'altezza vera del testo
function collapseLongMessages(listEl, needle) {
  if (needle) return; // la parola cercata potrebbe stare nella parte nascosta
  listEl.querySelectorAll(".message-row").forEach((row) => {
    const text = row.querySelector(".message-text");
    if (!text || text.scrollHeight <= COLLAPSED_HEIGHT + 40) return;
    const id = Number(row.dataset.messageId);
    const btn = el("button", "message-more-btn");
    btn.type = "button";
    const apply = () => {
      const expanded = expandedMessageIds.has(id);
      text.style.maxHeight = expanded ? "" : `${COLLAPSED_HEIGHT}px`;
      btn.textContent = expanded ? "Mostra meno" : "Mostra tutto";
    };
    btn.onclick = () => {
      if (!expandedMessageIds.delete(id)) expandedMessageIds.add(id);
      apply();
    };
    apply();
    text.after(btn);
  });
}

function drawMessages(chat) {
  const { listEl, nodeId } = chat;
  const messages = messagesCache.get(nodeId);
  const focused = listEl.contains(document.activeElement) ? document.activeElement.dataset.preserveFocusKey : null;
  const selection = focused ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
  listEl.innerHTML = "";
  if (!messages) return; // primo caricamento in corso

  const needle = searchOpen ? searchText.trim().toLowerCase() : "";
  const visible = needle ? messages.filter((m) => m.text.toLowerCase().includes(needle)) : messages;
  if (visible.length === 0) {
    listEl.appendChild(el("p", "messages-empty", needle
      ? "Nessun messaggio corrisponde alla ricerca."
      : "Nessun messaggio. Scrivi il primo qui sotto."));
    return;
  }

  let day = null;
  visible.forEach((message) => {
    if (dayOf(message.created_at) !== day) {
      day = dayOf(message.created_at);
      listEl.appendChild(el("div", "message-day", formatDay(day)));
    }
    listEl.appendChild(renderMessage(message, chat, needle));
  });
  collapseLongMessages(listEl, needle);

  const editor = listEl.querySelector(".message-edit");
  if (editor) {
    autoGrow(editor, 400);
    if (focused === "message-edit") {
      editor.focus();
      editor.setSelectionRange(...selection);
    }
  }
  listEl.scrollTop = scroll.atBottom ? listEl.scrollHeight : scroll.top;
}

function renderCompose(panel, chat) {
  const compose = el("div", "message-compose");
  const replyBar = el("div", "message-reply-bar");
  compose.appendChild(replyBar);

  const row = el("div", "message-compose-row");
  const textarea = el("textarea", "message-input");
  textarea.rows = 1;
  textarea.placeholder = "Scrivi un messaggio";
  textarea.title = "Invio per inviare, Maiusc+Invio per andare a capo";
  textarea.setAttribute("aria-label", "Scrivi un messaggio");
  textarea.dataset.preserveFocusKey = "message-compose";
  textarea.value = chat.draft.text;
  textarea.oninput = () => {
    chat.draft.text = textarea.value;
    autoGrow(textarea, COMPOSE_MAX_HEIGHT);
  };

  const send = async () => {
    const text = chat.draft.text;
    if (!text.trim() || chat.draft.sending) return;
    chat.draft.sending = true;
    try {
      await addMessage(chat.nodeId, text, chat.draft.replyTo?.id);
      // quello che è stato scritto durante l'invio non va perso
      if (chat.draft.text === text) chat.draft.text = "";
      chat.draft.replyTo = null;
      if (scroll.nodeId === chat.nodeId) scroll.atBottom = true;
      // un rerender durante l'invio può aver sostituito il pannello: si aggiorna quello attuale
      if (current?.kind === "chat" && current.nodeId === chat.nodeId) {
        const live = current.chat;
        live.textarea.value = live.draft.text;
        autoGrow(live.textarea, COMPOSE_MAX_HEIGHT);
        live.drawReplyBar();
        await live.refresh(true);
      }
    } catch (err) {
      alert(err.message);
    } finally {
      chat.draft.sending = false;
    }
  };
  textarea.onkeydown = (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send();
    }
  };
  row.appendChild(textarea);
  row.appendChild(iconButton("message-send-btn", "➤", "Invia", send));
  compose.appendChild(row);
  panel.appendChild(compose);

  chat.textarea = textarea;
  chat.drawReplyBar = () => {
    replyBar.innerHTML = "";
    const reply = chat.draft.replyTo;
    replyBar.classList.toggle("hidden", !reply);
    if (!reply) return;
    const quoted = el("div", "message-reply-text");
    quoted.appendChild(el("b", "", reply.author));
    quoted.appendChild(el("span", "", oneLine(reply.text)));
    replyBar.appendChild(quoted);
    replyBar.appendChild(iconButton("message-reply-cancel", "✕", "Annulla risposta", () => {
      chat.draft.replyTo = null;
      chat.drawReplyBar();
    }));
  };
  chat.drawReplyBar();
  autoGrow(textarea, COMPOSE_MAX_HEIGHT);
}

function renderChat(panel, nodeId, tasksById) {
  if (scroll.nodeId !== nodeId) {
    scroll = { nodeId, top: 0, atBottom: true };
    editing = null;
    searchOpen = false;
    searchText = "";
  }
  if (!drafts.has(nodeId)) drafts.set(nodeId, { text: "", replyTo: null, sending: false });
  const chat = { nodeId, draft: drafts.get(nodeId) };

  const header = el("div", "messages-header");
  if (state.chatListRootId !== null) {
    const rootName = tasksById[state.chatListRootId]?.title || "";
    header.appendChild(iconButton("messages-icon-btn", "←", `Torna all'elenco di ${rootName}`, () => {
      state.selectedNodeId = state.chatListRootId;
      state.chatOpen = false;
      rerender();
    }));
  }
  const title = el("h3", "messages-title", tasksById[nodeId]?.title || "Messaggi");
  title.title = title.textContent;
  header.appendChild(title);

  const searchBox = el("input", "messages-search-box");
  searchBox.type = "text";
  searchBox.placeholder = "Cerca nei messaggi...";
  searchBox.value = searchText;
  searchBox.dataset.preserveFocusKey = "messages-search";
  searchBox.classList.toggle("hidden", !searchOpen);
  searchBox.oninput = () => {
    searchText = searchBox.value;
    drawMessages(chat);
  };
  const toggleSearch = () => {
    searchOpen = !searchOpen;
    searchText = "";
    searchBox.value = "";
    searchBox.classList.toggle("hidden", !searchOpen);
    drawMessages(chat);
    if (searchOpen) searchBox.focus();
  };
  searchBox.onkeydown = (e) => {
    if (e.key === "Escape") toggleSearch();
  };
  header.appendChild(iconButton("messages-icon-btn", "🔍", "Cerca nei messaggi", toggleSearch));
  panel.append(header, searchBox);

  const listEl = el("div", "message-list");
  listEl.addEventListener("scroll", () => {
    // svuotando il pannello la lista esce dal documento: quello non è uno scorrimento dell'utente
    if (!listEl.isConnected) return;
    scroll.top = listEl.scrollTop;
    scroll.atBottom = listEl.scrollTop + listEl.clientHeight >= listEl.scrollHeight - 30;
  });
  panel.appendChild(listEl);
  chat.listEl = listEl;
  chat.draw = () => drawMessages(chat);

  // force: ridisegna anche a dati invariati (dopo un'azione dell'utente)
  chat.refresh = async (force = false) => {
    const seq = (chat.seq = (chat.seq || 0) + 1);
    const messages = await fetchMessages(nodeId);
    // superata da una richiesta più recente, o pannello già sostituito
    if (seq !== chat.seq || !listEl.isConnected) return;
    const changed = JSON.stringify(messages) !== JSON.stringify(messagesCache.get(nodeId));
    messagesCache.set(nodeId, messages);
    if (changed || force) chat.draw();
  };

  renderCompose(panel, chat);
  chat.draw(); // dopo la casella di scrittura, che riduce l'altezza della lista
  current = { kind: "chat", nodeId, chat, contentEl: listEl, refresh: chat.refresh };

  if (state.focusMessageInput) {
    state.focusMessageInput = false;
    chat.textarea.focus();
  }
}

// ---------------------------------------------------------------------------
// Elenco delle chat di un ramo
// ---------------------------------------------------------------------------

async function openChatFromList(taskId, rootId) {
  try {
    openChat(taskId, rootId);
    if (taskId === rootId) rerender(); // il ramo è già in vista
    else {
      state.searchText = ""; // un filtro di ricerca attivo potrebbe nasconderlo
      await jumpToTree(taskId);
    }
  } catch (err) {
    alert(err.message);
  }
}

function renderChatRow(rootId, taskId, title, chat) {
  const row = el("button", "chat-row");
  row.type = "button";
  const main = el("div", "chat-row-main");
  main.appendChild(el("div", "chat-row-title", taskId === rootId ? `${title} (questo nodo)` : title));
  const author = chat && (isMine(chat) ? "Tu" : chat.author);
  main.appendChild(el("div", "chat-row-preview", chat
    ? `${author}: ${oneLine(chat.text)}`
    : "Nessun messaggio, clicca per scrivere"));
  row.appendChild(main);
  if (chat) {
    const day = formatDay(dayOf(chat.created_at));
    row.appendChild(el("div", "chat-row-date", day === "Oggi" ? timeOf(chat.created_at) || day : day));
  }
  row.onclick = () => openChatFromList(taskId, rootId);
  return row;
}

function renderChatList(panel, rootId, tasksById) {
  const rootName = tasksById[rootId]?.title || "—";
  const header = el("div", "messages-header");
  header.appendChild(el("h3", "messages-title", "Messaggi"));
  panel.appendChild(header);
  panel.appendChild(el("p", "messages-subtitle", `${rootName} e i suoi nodi`));

  const listEl = el("div", "chat-list");
  panel.appendChild(listEl);

  const draw = () => {
    const chats = chatsCache.get(rootId);
    listEl.innerHTML = "";
    if (!chats) return;
    // il ramo stesso è sempre in cima, anche senza messaggi: è l'accesso alla sua chat
    listEl.appendChild(renderChatRow(rootId, rootId, rootName, chats.find((c) => c.task_id === rootId)));
    const others = chats.filter((c) => c.task_id !== rootId);
    others.forEach((c) => listEl.appendChild(renderChatRow(rootId, c.task_id, c.title, c)));
    if (others.length === 0) {
      listEl.appendChild(el("p", "messages-empty", "Nessun messaggio nei nodi sottostanti."));
    }
  };
  const refresh = async () => {
    const chats = await fetchChats(rootId);
    if (!listEl.isConnected) return;
    if (JSON.stringify(chats) === JSON.stringify(chatsCache.get(rootId))) return;
    chatsCache.set(rootId, chats);
    draw();
  };
  draw();
  current = { kind: "list", nodeId: rootId, contentEl: listEl, refresh };
}

// ---------------------------------------------------------------------------
// Pannello
// ---------------------------------------------------------------------------

// un errore in background (rete, sessione scaduta) si mostra solo se non c'è nulla da vedere
function refreshCurrent() {
  const shown = current;
  if (!shown) return;
  shown.refresh().catch((err) => {
    if (shown.contentEl.isConnected && !shown.contentEl.hasChildNodes()) {
      shown.contentEl.appendChild(el("p", "messages-empty", `Messaggi non disponibili: ${err.message}`));
    }
  });
}

export function renderMessagesPanel(sidePanel, focusToRestore) {
  current = null;
  const nodeId = state.selectedNodeId;
  const tasksById = byId(state.tasks);
  const panel = el("div", "messages-panel");
  sidePanel.appendChild(panel);

  // il nodo può essere sparito (eliminato, delega ritirata)
  if (nodeId === null || !tasksById[nodeId]) {
    editing = null;
    const header = el("div", "messages-header");
    header.appendChild(el("h3", "messages-title", "Messaggi"));
    panel.appendChild(header);
    panel.appendChild(el("p", "messages-empty", "Seleziona un nodo per leggere o scrivere i suoi messaggi."));
    return;
  }

  if (state.chatOpen) {
    renderChat(panel, nodeId, tasksById);
  } else {
    editing = null;
    renderChatList(panel, nodeId, tasksById);
  }
  restoreFocus(sidePanel, focusToRestore);
  refreshCurrent();
}

// i messaggi dei colleghi compaiono da soli nel pannello aperto. Non tocca la casella di
// scrittura; si ferma solo mentre si modifica un messaggio
export function initMessagesPolling() {
  setInterval(() => {
    if (document.hidden || editing || !state.currentUser || !current?.contentEl.isConnected) return;
    refreshCurrent();
  }, POLL_MS);
}
