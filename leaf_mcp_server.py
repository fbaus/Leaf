"""Server MCP (Model Context Protocol) di Leaf, lato server: endpoint POST /mcp.

Qui vive TUTTA la logica dei tool che Claude può chiamare (oggi sola lettura). Sui PC
dei colleghi gira solo `leaf_mcp/leaf_mcp.py`, un ponte stdio→HTTP generico che inoltra
ogni messaggio JSON-RPC a questo endpoint: aggiungere o cambiare un tool richiede solo
di aggiornare il server, nessuna reinstallazione sui PC.

Trasporto: sottoinsieme minimo di "Streamable HTTP" di MCP — il client manda un
messaggio JSON-RPC per POST e riceve la risposta come application/json (202 senza
corpo per le notifiche). Niente SSE, niente sessioni: non servono a tool sincroni.

Autenticazione: SOLO token Bearer personale (vedi `require_login` in app.py), mai il
cookie di sessione — così una pagina web aperta nel browser non può chiamare /mcp con
la sessione dell'utente. /mcp è l'unica route che accetta POST con il token: i tool
leggono i dati richiamando internamente le route GET esistenti con lo stesso token, così
i filtri di visibilità restano scritti una volta sola, nelle route.
"""

import json
from datetime import date

from flask import Blueprint, current_app, g, jsonify, request

from database import execute_db, query_one

SERVER_NAME = "leaf"
SERVER_VERSION = "2.2.0"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"

mcp_bp = Blueprint("mcp", __name__)
# nome completo dell'endpoint, usato da require_login in app.py
MCP_ENDPOINT = "mcp.mcp_endpoint"

STATUS_NAMES = {
    1: "Attivo", 2: "In ritardo", 3: "Bloccato", 4: "Pianificato", 5: "Dipendente",
    6: "Delegato", 7: "In lista", 8: "Quarantena", 9: "Completato", 10: "Interrotto",
}
STATUS_BY_NAME = {name.lower(): code for code, name in STATUS_NAMES.items()}


class LeafError(Exception):
    """Errore comprensibile da mostrare a Claude (e quindi all'utente)."""


# ---------------------------------------------------------------------------
# Accesso all'API di Leaf
# ---------------------------------------------------------------------------

def leaf_get(path):
    """GET interno su una route di Leaf, con lo stesso token Bearer della richiesta /mcp in
    corso: passa da require_login come una chiamata HTTP vera (stesso utente, stessi filtri
    di visibilità, sola lettura), ma senza uscire dal processo."""
    response = current_app.test_client().get(
        path, headers={"Authorization": request.headers.get("Authorization", "")}
    )
    if response.status_code == 404:
        raise LeafError("Elemento non trovato (o non visibile al tuo utente).")
    if response.status_code == 403:
        raise LeafError("Elemento non visibile al tuo utente.")
    if response.status_code != 200:
        raise LeafError(f"Leaf ha risposto con errore HTTP {response.status_code}.")
    return response.get_json()


def leaf_write(method, path, payload):
    """Scrittura interna su una route di Leaf (la stessa usata dal browser, quindi con
    tutte le sue validazioni e regole di dominio), con lo stesso token della richiesta
    /mcp. Il token di per sé è in sola lettura: require_login lascia passare la scrittura
    solo se arriva da qui (g.mcp_internal_write) e l'utente è abilitato. Torna
    (status HTTP, corpo JSON)."""
    g.mcp_internal_write = True
    try:
        response = current_app.test_client().open(
            path, method=method, json=payload,
            headers={"Authorization": request.headers.get("Authorization", "")},
        )
    finally:
        g.mcp_internal_write = False
    return response.status_code, (response.get_json(silent=True) or {})


def user_can_write():
    row = query_one("SELECT api_token_can_write FROM users WHERE id = ?", [g.api_user_id])
    return bool(row and row["api_token_can_write"])


def audit(tool, args, outcome, task_id=None):
    """Registro di ogni scrittura tentata tramite Claude (tabella mcp_audit_log)."""
    execute_db(
        "INSERT INTO mcp_audit_log (user_id, tool, arguments, outcome, task_id) VALUES (?, ?, ?, ?, ?)",
        (g.api_user_id, tool, json.dumps(args, ensure_ascii=False), outcome, task_id),
    )


def load_tasks():
    tasks = leaf_get("/tasks")
    return tasks, {t["id"]: t for t in tasks}


# ---------------------------------------------------------------------------
# Formattazione (testo compatto: è ciò che Claude legge)
# ---------------------------------------------------------------------------

def status_name(task):
    if task.get("children_count", 0) > 0:
        return "Ramo"
    if task.get("label") == "CHIUSO" and task.get("status") is None:
        return "Chiuso"
    return STATUS_NAMES.get(task.get("status"), "?")


def breadcrumb(task, tasks_by_id):
    names = []
    parent_id = task.get("parent_id")
    seen = set()
    while parent_id is not None and parent_id in tasks_by_id and parent_id not in seen:
        seen.add(parent_id)
        parent = tasks_by_id[parent_id]
        names.append(parent["title"])
        parent_id = parent.get("parent_id")
    return " > ".join(reversed(names))


def format_days(value):
    if value is None:
        return None
    return f"{value:g} gg"


def task_line(task, tasks_by_id):
    flags = []
    if task.get("expired"):
        flags.append("SCADUTO")
    elif task.get("deadline_approaching"):
        flags.append("scadenza vicina")
    if task.get("urgent"):
        flags.append("urgente")
    if task.get("focus"):
        flags.append("focus")
    if task.get("completion_pending"):
        flags.append("completamento da confermare")
    if task.get("delegation_status") == "in_attesa":
        flags.append("delega in attesa")

    parts = [f"#{task['id']} [{status_name(task)}] {task['title']}"]
    path = breadcrumb(task, tasks_by_id)
    if path:
        parts.append(f"in: {path}")
    code = project_code(task, tasks_by_id)
    if code:
        parts.append(f"progetto {code}")
    dates = []
    if task.get("execution_date"):
        dates.append(f"EX {task['execution_date']}")
    if task.get("deadline"):
        dates.append(f"DL {task['deadline']}")
    if dates:
        parts.append(" ".join(dates))
    if task.get("estimated_days") is not None:
        parts.append(f"stima {format_days(task['estimated_days'])}")
    if task.get("executor_username"):
        parts.append(f"esecutore {task['executor_username']}")
    if task.get("committente_username"):
        parts.append(f"committente {task['committente_username']}")
    if task.get("assegnato"):
        parts.append(f"assegnato a {task['assegnato']}")
    if flags:
        parts.append("(" + ", ".join(flags) + ")")
    return " | ".join(parts)


def project_code(task, tasks_by_id):
    node = task
    seen = set()
    while node is not None and node["id"] not in seen:
        seen.add(node["id"])
        if node.get("project_code"):
            return node["project_code"]
        node = tasks_by_id.get(node.get("parent_id"))
    return task.get("ticket_project_code")


def is_leaf(task):
    return task.get("children_count", 0) == 0


def is_open(task):
    return is_leaf(task) and task.get("label") == "APERTO"


def descendants_ids(root_id, tasks):
    children = {}
    for t in tasks:
        if t.get("parent_id") is not None:
            children.setdefault(t["parent_id"], []).append(t["id"])
    result, stack = set(), [root_id]
    while stack:
        node = stack.pop()
        for child in children.get(node, []):
            if child not in result:
                result.add(child)
                stack.append(child)
    return result


def limit_lines(lines, limit, noun="task"):
    if not lines:
        return f"Nessun {noun} corrisponde ai criteri."
    shown = lines[:limit]
    text = "\n".join(shown)
    if len(lines) > limit:
        text += f"\n… altri {len(lines) - limit} {noun} non mostrati (restringi i filtri o aumenta 'limit')."
    return f"{len(lines)} risultati:\n" + text


# ---------------------------------------------------------------------------
# Tool
# ---------------------------------------------------------------------------

def tool_whoami(_args):
    me = leaf_get("/me")
    role = "superuser" if me.get("is_superuser") else "utente"
    return f"Connesso a Leaf come {me['username']} ({role}). Data odierna: {date.today().isoformat()}."


def tool_list_tasks(args):
    tasks, by_id = load_tasks()
    selected = tasks

    if args.get("project_id") is not None:
        ids = descendants_ids(int(args["project_id"]), tasks) | {int(args["project_id"])}
        selected = [t for t in selected if t["id"] in ids]
    if args.get("project_code"):
        code = args["project_code"].strip().lower()
        selected = [t for t in selected if (project_code(t, by_id) or "").lower() == code]

    only_leaves = args.get("only_leaves", True)
    if only_leaves:
        selected = [t for t in selected if is_leaf(t)]
    if args.get("open_only", True):
        selected = [t for t in selected if t.get("label") == "APERTO" or not is_leaf(t)]
        if only_leaves:
            selected = [t for t in selected if is_open(t)]
    if not args.get("include_hidden", False):
        selected = [t for t in selected if not t.get("hidden_in_foglie")]

    if args.get("status"):
        wanted = args["status"].strip().lower()
        if wanted not in STATUS_BY_NAME:
            raise LeafError("Stato sconosciuto. Valori ammessi: " + ", ".join(STATUS_NAMES.values()) + ".")
        selected = [t for t in selected if t.get("status") == STATUS_BY_NAME[wanted]]
    if args.get("deadline_before"):
        limit_date = args["deadline_before"]
        selected = [t for t in selected if t.get("deadline") and t["deadline"] <= limit_date]
    if args.get("overdue"):
        selected = [t for t in selected if t.get("expired")]
    if args.get("executor"):
        who = args["executor"].strip().lower()
        selected = [t for t in selected if (t.get("executor_username") or "").lower() == who]
    if args.get("text"):
        needle = args["text"].strip().lower()
        selected = [t for t in selected if needle in (t["title"] + " " + (t.get("description") or "")).lower()]

    selected.sort(key=lambda t: (t.get("deadline") or "9999-99-99", t["id"]))
    lines = [task_line(t, by_id) for t in selected]
    return limit_lines(lines, int(args.get("limit", 50)))


def tool_search_tasks(args):
    query = (args.get("query") or "").strip().lower()
    if not query:
        raise LeafError("Indica il testo da cercare in 'query'.")
    tasks, by_id = load_tasks()
    hits = []
    for t in tasks:
        haystack = " ".join([
            t["title"], t.get("description") or "", project_code(t, by_id) or "",
            t.get("assegnato") or "", t.get("executor_username") or "", t.get("owner_username") or "",
        ]).lower()
        if query in haystack:
            hits.append(t)
    hits.sort(key=lambda t: t["id"])
    return limit_lines([task_line(t, by_id) for t in hits], int(args.get("limit", 30)))


def truncate(text, size):
    text = (text or "").strip()
    return text if len(text) <= size else text[:size] + "… [troncata]"


def tool_get_task(args):
    task_id = int(args["task_id"])
    tasks, by_id = load_tasks()
    task = by_id.get(task_id)
    if task is None:
        raise LeafError(f"Task #{task_id} non trovato (o non visibile al tuo utente).")

    out = [task_line(task, by_id)]
    if task.get("description"):
        out.append(f"Descrizione: {task['description']}")
    out.append(f"Proprietario: {task.get('owner_username')}")
    if task.get("dependency_ids"):
        hidden = {e["id"]: e for e in task.get("external_dependencies") or []}
        deps = [
            f"#{d} {by_id[d]['title']}" if d in by_id
            else f"#{d} {hidden[d]['title']} (di {hidden[d]['owner_username']}, deadline {hidden[d]['deadline'] or '—'})" if d in hidden
            else f"#{d}"
            for d in task["dependency_ids"]
        ]
        out.append("Dipende da: " + "; ".join(deps))
    if task.get("branch_closed_status"):
        out.append(f"Ramo chiuso come: {STATUS_NAMES.get(task['branch_closed_status'])}")
    if task.get("carico_lavoro") is not None:
        out.append(f"Carico di lavoro odierno: {task['carico_lavoro']}%")

    children = sorted((t for t in tasks if t.get("parent_id") == task_id), key=lambda t: t["id"])
    if children:
        out.append(f"\nSotto-attività ({len(children)}):")
        out.extend("  " + task_line(c, by_id) for c in children)

    try:
        checklist = leaf_get(f"/tasks/{task_id}/checklist")
    except LeafError:
        checklist = []  # non visibile al committente: nessun errore, semplicemente assente
    if checklist:
        out.append(f"\nChecklist ({sum(1 for c in checklist if c['completed'])}/{len(checklist)} fatte):")
        for item in checklist:
            extra = f" (DL {item['deadline']})" if item.get("deadline") else ""
            out.append(f"  [{'x' if item['completed'] else ' '}] {item['description']}{extra}")

    try:
        notes = leaf_get(f"/tasks/{task_id}/messages")
    except LeafError:
        notes = []
    notes = [n for n in notes if not n["deleted"]]
    if notes:
        recent = notes[-10:][::-1]
        out.append(f"\nMessaggi (ultimi {len(recent)} di {len(notes)}, usa get_notes per tutti):")
        for n in recent:
            out.append(f"  --- {message_heading(n)} ---\n{truncate(n['text'], 800)}")
    return "\n".join(out)


def tool_get_task_tree(args):
    tasks, by_id = load_tasks()
    max_depth = max(1, min(int(args.get("max_depth", 3)), 8))
    children = {}
    for t in tasks:
        children.setdefault(t.get("parent_id"), []).append(t)
    for kids in children.values():
        kids.sort(key=lambda t: t["id"])

    if args.get("task_id") is not None:
        root = by_id.get(int(args["task_id"]))
        if root is None:
            raise LeafError("Task non trovato (o non visibile al tuo utente).")
        roots = [root]
    else:
        # radici: nodi senza genitore visibile (comprende le deleghe, che per l'esecutore
        # sono radici nel suo albero)
        roots = [t for t in tasks if t.get("parent_id") is None or t["parent_id"] not in by_id]
        roots.sort(key=lambda t: t["id"])

    lines = []

    def walk(node, depth):
        lines.append("  " * depth + task_line_short(node))
        if depth + 1 >= max_depth:
            hidden = len(children.get(node["id"], []))
            if hidden:
                lines.append("  " * (depth + 1) + f"… {hidden} sotto-attività (aumenta max_depth)")
            return
        for child in children.get(node["id"], []):
            walk(child, depth + 1)

    for r in roots:
        walk(r, 0)
    if len(lines) > 400:
        lines = lines[:400] + ["… albero troncato: indica un task_id o riduci max_depth."]
    return "\n".join(lines) if lines else "Nessun task."


def task_line_short(task):
    bits = [f"#{task['id']} [{status_name(task)}] {task['title']}"]
    if task.get("deadline"):
        bits.append(f"DL {task['deadline']}")
    if task.get("expired"):
        bits.append("SCADUTO")
    if task.get("executor_username"):
        bits.append(f"→ {task['executor_username']}")
    return " | ".join(bits)


def message_heading(message):
    heading = f"{message['created_at']} · {message['author']}"
    if message["forwarded_from"]:
        heading += f" · inoltrato da {message['forwarded_from']}"
    if message["reply_to"] and not message["reply_to"]["deleted"]:
        reply = message["reply_to"]
        quoted = truncate(" ".join(reply["text"].split()), 80)
        heading += f' · in risposta a {reply["author"]}: "{quoted}"'
    return heading


def tool_get_notes(args):
    task_id = int(args["task_id"])
    subtree = args.get("subtree", False)
    limit = int(args.get("limit", 30))
    notes = leaf_get(f"/tasks/{task_id}/messages" + ("?subtree=1" if subtree else ""))
    notes = [n for n in notes if not n["deleted"]]
    if not notes:
        return "Nessun messaggio."
    tasks, by_id = load_tasks()
    notes.reverse()  # dal più recente
    out = [f"{len(notes)} messaggi (mostro i {min(limit, len(notes))} più recenti):"]
    for n in notes[:limit]:
        title = by_id.get(n["task_id"], {}).get("title", "?")
        out.append(f"\n--- {message_heading(n)} · task #{n['task_id']} {title} ---\n{truncate(n['text'], 3000)}")
    return "\n".join(out)


def tool_get_workload(_args):
    users = leaf_get("/workload")
    out = []
    for u in sorted(users, key=lambda u: -u["workload_today"]):
        out.append(f"{u['username']}: carico odierno {u['workload_today']}%, {u['delegated_count']} progetti/deleghe")
        for entry in u["delegated"] + u["own_projects"]:
            out.append(
                f"    {entry['project_code']} {entry['title']} — carico {entry['carico_lavoro']}%, "
                f"avanzamento {entry['avanzamento']}%, DL {entry['deadline'] or '-'}"
                if entry.get("avanzamento") is not None else
                f"    {entry['project_code']} {entry['title']} — carico {entry['carico_lavoro']}%, "
                f"DL {entry['deadline'] or '-'}"
            )
    return "\n".join(out) if out else "Nessun dato di carico di lavoro."


def leaf_data_lost_on_conversion(task):
    """Cosa perderebbe (o vedrebbe sovrascritto) una foglia diventando ramo: stato,
    date (ricalcolate dai figli), stima, assegnatario, dipendenze, focus, delega.
    Lista vuota = foglia "vuota" (tipicamente appena creata): conversione innocua."""
    lost = []
    if task.get("label") != "APERTO":
        lost.append("stato di chiusura")
    if task.get("execution_date") or task.get("deadline"):
        lost.append("date (verrebbero ricalcolate dai sotto-nodi)")
    if task.get("estimated_days") is not None:
        lost.append("stima")
    if task.get("assegnato"):
        lost.append("assegnatario")
    if task.get("dependency_ids"):
        lost.append("dipendenze")
    if task.get("focus"):
        lost.append("focus")
    if task.get("executor_user_id") is not None or task.get("ticket_owner_id") is not None:
        lost.append("delega")
    return lost


def tool_create_task(args):
    title = (args.get("title") or "").strip()
    if not title:
        raise LeafError("Indica il titolo del nuovo nodo in 'title'.")
    payload = {"title": title}
    for key in ("description", "execution_date", "deadline", "estimated_days", "project_code"):
        if args.get(key) not in (None, ""):
            payload[key] = args[key]

    tasks, by_id = load_tasks()
    parent = None
    if args.get("parent_id") is not None:
        parent_id = int(args["parent_id"])
        parent = by_id.get(parent_id)
        if parent is None:
            raise LeafError(f"Nodo padre #{parent_id} non trovato (o non visibile al tuo utente).")
        lost = leaf_data_lost_on_conversion(parent) if is_leaf(parent) else []
        if lost and not args.get("convert_leaf"):
            # in Leaf aggiungere un figlio a una foglia la trasforma in ramo: se la foglia
            # ha dati che andrebbero persi, mai senza un sì esplicito dell'utente. Una
            # foglia vuota (es. il progetto appena creato) invece si converte senza chiedere
            raise LeafError(
                f"#{parent_id} \"{parent['title']}\" è una foglia con dati: aggiungendole un sotto-nodo "
                f"diventa un ramo e perde {', '.join(lost)}. NON decidere tu: chiedi all'utente se vuole "
                "procedere, e solo dopo un suo sì esplicito in questa conversazione richiama create_task "
                "con convert_leaf=true."
            )
        payload["parent_id"] = parent_id

    status, body = leaf_write("POST", "/tasks", payload)
    if status != 201:
        reason = body.get("error") or f"errore HTTP {status}"
        audit("create_task", args, f"rifiutato: {reason}")
        raise LeafError(f"Leaf non ha creato il nodo: {reason}")
    new_id = body["id"]
    audit("create_task", args, "creato", new_id)

    tasks, by_id = load_tasks()
    created = by_id.get(new_id)
    text = "Creato: " + (task_line(created, by_id) if created else f"#{new_id} {title}")
    if parent is not None and is_leaf(parent):
        text += f"\n(#{parent['id']} \"{parent['title']}\" ora è un ramo.)"
    return text


# campi della finestra di configurazione che update_task passa così come sono a PUT /tasks/<id>
UPDATE_PLAIN_FIELDS = (
    "title", "description", "execution_date", "deadline", "estimated_days",
    "assegnato", "project_code", "dependency_ids",
)
LEAF_STATES = {"aperto": None, "quarantena": 8, "completato": 9, "interrotto": 10}
BRANCH_STATES = {"aperto": None, "quarantena": 8, "interrotto": 10}


def tool_update_task(args):
    """Modifica i parametri di un task come dalla finestra di configurazione di Leaf: passa
    da PUT /tasks/<id> (e PATCH .../focus), quindi con le stesse regole del browser."""
    task_id = int(args["task_id"])
    tasks, by_id = load_tasks()
    task = by_id.get(task_id)
    if task is None:
        raise LeafError(f"Task #{task_id} non trovato (o non visibile al tuo utente).")

    payload = {key: args[key] for key in UPDATE_PLAIN_FIELDS if key in args}
    if "dependency_ids" in payload:
        payload["dependency_ids"] = [int(x) for x in payload["dependency_ids"] or []]

    if args.get("state") is not None:
        state = str(args["state"]).strip().lower()
        if is_leaf(task):
            if state not in LEAF_STATES:
                raise LeafError("Stato non valido per una foglia: usa aperto, quarantena, completato o interrotto.")
            payload["label"] = "APERTO" if state == "aperto" else "CHIUSO"
            if state != "aperto":
                payload["status"] = LEAF_STATES[state]
        else:
            # su un ramo "chiuso" è solo un'etichetta di visibilità (branch_closed_status)
            if state not in BRANCH_STATES:
                raise LeafError("Stato non valido per un ramo: usa aperto, quarantena o interrotto.")
            payload["branch_closed_status"] = BRANCH_STATES[state]

    focus = args.get("focus")
    if not payload and focus is None:
        raise LeafError("Nessuna modifica indicata.")

    # fotografia dei valori prima della modifica, per il registro (e per poter rimediare)
    before_keys = set(payload) | ({"focus"} if focus is not None else set())
    before = {key: task.get(key) for key in before_keys}
    before["status"] = task.get("status")
    before["label"] = task.get("label")
    logged = {"richiesta": args, "prima": before}

    if payload:
        status, body = leaf_write("PUT", f"/tasks/{task_id}", payload)
        if status != 200:
            reason = body.get("error") or f"errore HTTP {status}"
            audit("update_task", logged, f"rifiutato: {reason}", task_id)
            raise LeafError(f"Leaf non ha modificato il task: {reason}")
    if focus is not None:
        status, body = leaf_write("PATCH", f"/tasks/{task_id}/focus", {"focus": bool(focus)})
        if status != 200:
            reason = body.get("error") or f"errore HTTP {status}"
            outcome = "focus rifiutato" + (" (altri campi modificati)" if payload else "") + f": {reason}"
            audit("update_task", logged, outcome, task_id)
            raise LeafError(
                ("Campi modificati, ma " if payload else "") + f"Leaf non ha cambiato il focus: {reason}"
            )
    audit("update_task", logged, "modificato", task_id)

    tasks, by_id = load_tasks()
    updated = by_id.get(task_id)
    lines = ["Modificato: " + (task_line(updated, by_id) if updated else f"#{task_id}")]
    for key in sorted(before_keys):
        old = before.get(key)
        new = updated.get(key) if updated else None
        if old != new:
            lines.append(f"  {key}: {old!r} → {new!r}")
    return "\n".join(lines)


TOOLS = {
    "whoami": {
        "fn": tool_whoami,
        "description": "Dice con quale utente Leaf è connesso il connettore e la data odierna. Utile per verificare la connessione.",
        "schema": {"type": "object", "properties": {}},
    },
    "list_tasks": {
        "fn": tool_list_tasks,
        "description": (
            "Elenca i task di Leaf dell'utente, ordinati per scadenza. Di default solo le foglie aperte (le "
            "attività davvero lavorabili). Filtri opzionali: progetto, stato, scadenza, esecutore, testo. "
            "Stati: Attivo, In ritardo, Bloccato, Pianificato, Dipendente, Delegato, In lista, Quarantena, "
            "Completato, Interrotto. Date in formato AAAA-MM-GG."
        ),
        "schema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer", "description": "ID di un nodo: limita a quel sottoalbero."},
                "project_code": {"type": "string", "description": "Codice progetto, es. 123-2026."},
                "status": {"type": "string", "description": "Nome dello stato (solo foglie)."},
                "deadline_before": {"type": "string", "description": "Solo task con scadenza (DL) entro questa data."},
                "overdue": {"type": "boolean", "description": "Solo task scaduti."},
                "executor": {"type": "string", "description": "Username dell'esecutore (task delegati)."},
                "text": {"type": "string", "description": "Testo da cercare in titolo/descrizione."},
                "only_leaves": {"type": "boolean", "description": "Solo foglie (default true). false include anche i rami."},
                "open_only": {"type": "boolean", "description": "Solo aperti (default true). false include i chiusi."},
                "include_hidden": {"type": "boolean", "description": "Includi i rami nascosti perché chiusi (default false)."},
                "limit": {"type": "integer", "description": "Numero massimo di risultati (default 50)."},
            },
        },
    },
    "search_tasks": {
        "fn": tool_search_tasks,
        "description": "Cerca testo in titolo, descrizione, codice progetto, assegnatario, proprietario ed esecutore di tutti i task (anche chiusi e rami).",
        "schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Testo da cercare."},
                "limit": {"type": "integer", "description": "Numero massimo di risultati (default 30)."},
            },
            "required": ["query"],
        },
    },
    "get_task": {
        "fn": tool_get_task,
        "description": "Dettaglio completo di un task: percorso, date, stato, dipendenze, sotto-attività, checklist e ultimi messaggi.",
        "schema": {
            "type": "object",
            "properties": {"task_id": {"type": "integer", "description": "ID del task (il numero dopo # nei risultati)."}},
            "required": ["task_id"],
        },
    },
    "get_task_tree": {
        "fn": tool_get_task_tree,
        "description": "Mostra la struttura ad albero (progetto → sotto-attività). Senza task_id parte da tutte le radici.",
        "schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer", "description": "Nodo da cui partire (opzionale)."},
                "max_depth": {"type": "integer", "description": "Livelli da mostrare (default 3, max 8)."},
            },
        },
    },
    "get_notes": {
        "fn": tool_get_notes,
        "description": "Messaggi (la chat, un tempo chiamati note) di un task, dai più recenti: allineamenti e appunti, non requisiti. Con subtree=true include anche quelli dei sotto-task.",
        "schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "subtree": {"type": "boolean", "description": "Includi i messaggi di tutto il sottoalbero (default false)."},
                "limit": {"type": "integer", "description": "Numero massimo di messaggi (default 30)."},
            },
            "required": ["task_id"],
        },
    },
    "get_workload": {
        "fn": tool_get_workload,
        "description": "Carico di lavoro per utente: progetti/deleghe attive di ciascuno con carico odierno e avanzamento.",
        "schema": {"type": "object", "properties": {}},
    },
    "create_task": {
        "fn": tool_create_task,
        "write": True,
        "description": (
            "Crea un nuovo nodo in Leaf: un progetto radice (senza parent_id) o un sotto-nodo di un nodo "
            "esistente (per modificare un nodo esistente usa update_task). Prima di crearne più d'uno, riepiloga all'utente cosa stai per creare. Sotto una "
            "foglia vuota (es. un progetto appena creato) si possono aggiungere sotto-nodi liberamente; se "
            "invece la foglia ha dati (date, stima, assegnatario, dipendenze...), lo strumento rifiuta e "
            "serve convert_leaf=true, da usare SOLO dopo un sì esplicito dell'utente, mai deciso da te. "
            "Date in formato AAAA-MM-GG; con la data di esecuzione serve anche la deadline."
        ),
        "schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Titolo (max 60 caratteri)."},
                "parent_id": {"type": "integer", "description": "ID del nodo padre. Ometti per creare un progetto radice."},
                "description": {"type": "string", "description": "Descrizione (opzionale)."},
                "execution_date": {"type": "string", "description": "Data di esecuzione EX, AAAA-MM-GG (opzionale)."},
                "deadline": {"type": "string", "description": "Scadenza DL, AAAA-MM-GG (opzionale)."},
                "estimated_days": {"type": "number", "description": "Tempo stimato in giorni (opzionale)."},
                "project_code": {"type": "string", "description": "Codice progetto, solo per un progetto radice e se l'utente è autorizzato (opzionale)."},
                "convert_leaf": {"type": "boolean", "description": "Serve solo se il padre è una foglia con dati: true SOLO dopo che l'utente ha detto sì esplicitamente in questa conversazione."},
            },
            "required": ["title"],
        },
    },
    "update_task": {
        "fn": tool_update_task,
        "write": True,
        "description": (
            "Modifica i parametri di un task esistente come dalla finestra di configurazione di Leaf: "
            "titolo, descrizione, date EX/DL, stima, assegnatario, codice progetto, dipendenze, stato "
            "aperto/chiuso e focus. Passa solo i campi da cambiare; per svuotare un campo passa null. "
            "Le regole di Leaf restano valide (es. date e stima di un ramo sono calcolate dai figli, lo "
            "stato di una foglia aperta è automatico). Non cancella né sposta nodi e non gestisce deleghe. "
            "Modifica solo ciò che l'utente ha chiesto; se le modifiche riguardano più task, riepilogale "
            "prima all'utente. Date in formato AAAA-MM-GG."
        ),
        "schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer", "description": "ID del task da modificare."},
                "title": {"type": "string", "description": "Nuovo titolo (max 60 caratteri)."},
                "description": {"type": ["string", "null"], "description": "Nuova descrizione (max 1000 caratteri); null per svuotarla."},
                "execution_date": {"type": ["string", "null"], "description": "Data di esecuzione EX (solo foglie); null per toglierla."},
                "deadline": {"type": ["string", "null"], "description": "Scadenza DL (solo foglie); null per toglierla."},
                "estimated_days": {"type": ["number", "null"], "description": "Tempo stimato in giorni (solo foglie); null per toglierlo."},
                "assegnato": {"type": ["string", "null"], "description": "Assegnatario esterno (testo libero, max 20 caratteri; servono EX e DL); null per toglierlo."},
                "project_code": {"type": ["string", "null"], "description": "Codice progetto XXX-20AA (solo progetti radice, se autorizzato); null per toglierlo."},
                "dependency_ids": {"type": "array", "items": {"type": "integer"}, "description": "Elenco COMPLETO dei task da cui dipende (sostituisce quello attuale; [] per nessuna)."},
                "state": {"type": "string", "enum": ["aperto", "quarantena", "completato", "interrotto"], "description": "Foglia: riapre o chiude con quello stato. Ramo: aperto, quarantena o interrotto (solo etichetta di visibilità)."},
                "focus": {"type": "boolean", "description": "true per mettere il focus su questa foglia (toglie quello attuale), false per toglierlo."},
            },
            "required": ["task_id"],
        },
    },
}


# ---------------------------------------------------------------------------
# Protocollo MCP su HTTP (JSON-RPC 2.0, un messaggio per POST)
# ---------------------------------------------------------------------------

def rpc_result(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def rpc_error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def tool_text(text, is_error=False):
    result = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["isError"] = True
    return result


def handle(message):
    """Gestisce un messaggio JSON-RPC; torna la risposta, o None per le notifiche."""
    method = message.get("method")
    request_id = message.get("id")
    params = message.get("params") or {}

    if request_id is None:
        return None  # notifica (es. notifications/initialized): nessuna risposta

    if method == "initialize":
        return rpc_result(request_id, {
            "protocolVersion": params.get("protocolVersion", DEFAULT_PROTOCOL_VERSION),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })
    if method == "ping":
        return rpc_result(request_id, {})
    if method == "tools/list":
        # gli strumenti di scrittura compaiono solo a chi è abilitato (grant-token-write)
        can_write = user_can_write()
        return rpc_result(request_id, {"tools": [
            {
                "name": name,
                "description": t["description"],
                "inputSchema": t["schema"],
                "annotations": (
                    {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
                    if t.get("write") else {"readOnlyHint": True, "openWorldHint": False}
                ),
            }
            for name, t in TOOLS.items()
            if can_write or not t.get("write")
        ]})
    if method == "tools/call":
        name = params.get("name")
        tool = TOOLS.get(name)
        if tool is None:
            return rpc_error(request_id, -32602, f"Tool sconosciuto: {name}")
        if tool.get("write") and not user_can_write():
            return rpc_result(request_id, tool_text(
                "Il tuo token Leaf è di sola lettura: per creare nodi tramite Claude chiedi "
                "all'amministratore di abilitarlo (manage_users.py grant-token-write).", is_error=True))
        try:
            return rpc_result(request_id, tool_text(tool["fn"](params.get("arguments") or {})))
        except LeafError as e:
            return rpc_result(request_id, tool_text(str(e), is_error=True))
        except (KeyError, TypeError, ValueError) as e:
            return rpc_result(request_id, tool_text(f"Parametri non validi: {e!r}", is_error=True))
        except Exception as e:  # un errore in un tool non deve diventare un 500 opaco
            current_app.logger.exception("errore inatteso nel tool MCP %s", name)
            return rpc_result(request_id, tool_text(f"Errore interno di Leaf: {e!r}", is_error=True))
    return rpc_error(request_id, -32601, f"Metodo non supportato: {method}")


@mcp_bp.route("/mcp", methods=["POST"])
def mcp_endpoint():
    message = request.get_json(silent=True)
    if not isinstance(message, dict):
        return rpc_error(None, -32700, "Atteso un singolo messaggio JSON-RPC"), 400
    response = handle(message)
    if response is None:
        return "", 202
    return jsonify(response)
