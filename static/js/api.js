async function handle(resp) {
  if (!resp.ok) {
    let message = `Errore HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      if (data && data.error) message = data.error;
    } catch (e) {
      /* risposta senza corpo JSON */
    }
    throw new Error(message);
  }
  if (resp.status === 204) return null;
  const text = await resp.text();
  return text ? JSON.parse(text) : null;
}

function postJson(url, method, body) {
  return fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then(handle);
}

export function fetchTasks(seeAll = false) {
  return fetch(seeAll ? "/tasks?all=1" : "/tasks").then(handle);
}

export function createTask(payload) {
  return postJson("/tasks", "POST", payload);
}

export function updateTask(id, payload) {
  return postJson(`/tasks/${id}`, "PUT", payload);
}

export function setFocus(id, focus) {
  return postJson(`/tasks/${id}/focus`, "PATCH", { focus });
}

export function recomputeRollup(id) {
  return postJson(`/tasks/${id}/recompute-rollup`, "POST", {});
}

export function fetchCaricoLeaves(id) {
  return fetch(`/tasks/${id}/carico-leaves`).then(handle);
}

// carico delle foglie passate per id (già appiattite e filtrate lato client, vedi
// render_leaves.js/render_calendar.js): a differenza di fetchCaricoLeaves non cammina un
// sottoalbero da un id radice
export function fetchLeavesCarico(ids) {
  return postJson("/leaves-carico", "POST", { ids });
}

export function moveTask(id, parentId) {
  return postJson(`/tasks/${id}/parent`, "PATCH", { parent_id: parentId });
}

export function deleteTask(id) {
  return fetch(`/tasks/${id}`, { method: "DELETE" }).then(handle);
}

export function addDependency(taskId, depId) {
  return postJson(`/tasks/${taskId}/dependencies`, "POST", { depends_on_id: depId });
}

export function removeDependency(taskId, depId) {
  return fetch(`/tasks/${taskId}/dependencies/${depId}`, { method: "DELETE" }).then(handle);
}

export function fetchAncestors(id) {
  return fetch(`/tasks/${id}/ancestors`).then(handle);
}

export function fetchMessages(taskId) {
  return fetch(`/tasks/${taskId}/messages`).then(handle);
}

// i nodi del sottoalbero che hanno messaggi, con l'ultimo di ciascuno
export function fetchChats(taskId) {
  return fetch(`/tasks/${taskId}/chats`).then(handle);
}

export function addMessage(taskId, text, replyToId = null) {
  return postJson(`/tasks/${taskId}/messages`, "POST", { text, reply_to_id: replyToId });
}

export function updateMessage(messageId, text) {
  return postJson(`/messages/${messageId}`, "PUT", { text });
}

export function deleteMessage(messageId) {
  return fetch(`/messages/${messageId}`, { method: "DELETE" }).then(handle);
}

export function forwardMessage(messageId, taskId) {
  return postJson(`/messages/${messageId}/forward`, "POST", { task_id: taskId });
}

export function openNotePath(path) {
  return postJson("/notes/open-path", "POST", { path });
}

export function notePreviewUrl(path) {
  return `/notes/preview?path=${encodeURIComponent(path)}`;
}

export function fetchChecklist(taskId) {
  return fetch(`/tasks/${taskId}/checklist`).then(handle);
}

export function addChecklistItem(taskId, payload) {
  return postJson(`/tasks/${taskId}/checklist`, "POST", payload);
}

export function updateChecklistItem(itemId, payload) {
  return postJson(`/checklist/${itemId}`, "PUT", payload);
}

export function deleteChecklistItem(itemId) {
  return fetch(`/checklist/${itemId}`, { method: "DELETE" }).then(handle);
}

export function convertAllChecklistItems(taskId) {
  return postJson(`/tasks/${taskId}/checklist/convert-all`, "POST", {});
}

export function fetchPlanningBlocks() {
  return fetch("/planning").then(handle);
}

export function createPlanningBlock(payload) {
  return postJson("/planning", "POST", payload);
}

export function updatePlanningBlock(blockId, payload) {
  return postJson(`/planning/${blockId}`, "PUT", payload);
}

export function deletePlanningBlock(blockId) {
  return fetch(`/planning/${blockId}`, { method: "DELETE" }).then(handle);
}

export function login(username, password) {
  return postJson("/login", "POST", { username, password });
}

export function logout() {
  return postJson("/logout", "POST", {});
}

export function fetchMe() {
  return fetch("/me").then(handle);
}

export function fetchUsers() {
  return fetch("/users").then(handle);
}

export function fetchWorkload() {
  return fetch("/workload").then(handle);
}

export function delegateTask(id, payload) {
  return postJson(`/tasks/${id}/delegate`, "POST", payload);
}

export function acceptDelegation(id) {
  return postJson(`/tasks/${id}/accept-delegation`, "POST", {});
}

export function acceptDelegationAsTicket(id) {
  return postJson(`/tasks/${id}/accept-as-ticket`, "POST", {});
}

export function withdrawDelegation(id) {
  return postJson(`/tasks/${id}/withdraw-delegation`, "POST", {});
}

export function cancelDelegation(id) {
  return postJson(`/tasks/${id}/cancel-delegation`, "POST", {});
}

export function ackCancelNotice(id) {
  return postJson(`/tasks/${id}/ack-cancel-notice`, "POST", {});
}

export function declineDelegation(id) {
  return postJson(`/tasks/${id}/decline-delegation`, "POST", {});
}

export function confirmCompletion(id) {
  return postJson(`/tasks/${id}/confirm-completion`, "POST", {});
}

export function rejectCompletion(id) {
  return postJson(`/tasks/${id}/reject-completion`, "POST", {});
}

export function fetchNotifications() {
  return fetch("/notifications").then(handle);
}

export function markNotificationRead(id) {
  return postJson(`/notifications/${id}/read`, "POST", {});
}

export function markNotificationsReadUpTo(id) {
  return postJson("/notifications/read-all", "POST", { up_to_id: id });
}
