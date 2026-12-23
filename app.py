import mimetypes
import os
import re
from datetime import date, datetime, timedelta
from functools import wraps

from flask import Flask, g, jsonify, request, render_template, send_file, session
from werkzeug.security import check_password_hash
from config import hash_api_token, load_secret_key
from database import query_db, query_one, execute_db, execute_transaction
from leaf_mcp_server import MCP_ENDPOINT, mcp_bp
from version import VERSION, VERSION_DATE

# Su alcune installazioni Windows il registro di sistema associa .js/.css a un
# Content-Type sbagliato (es. text/plain): i browser rifiutano di eseguire
# <script type="module"> se il server non risponde con un mimetype JS corretto.
# Flask/Werkzeug leggono il tipo tramite mimetypes.guess_type, che si basa sul
# registro di Windows — queste righe forzano l'associazione corretta a prescindere
# da come è configurata la macchina che serve l'app.
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")

app = Flask(__name__)
app.secret_key = load_secret_key()
app.permanent_session_lifetime = timedelta(days=30)
app.register_blueprint(mcp_bp)  # POST /mcp: server MCP per Claude Desktop (leaf_mcp_server.py)


# status: 1 ATTIVO, 2 IN RITARDO, 3 BLOCCATO, 4 PIANIFICATO, 5 DIPENDENTE,
#         6 DELEGATO, 7 IN LISTA, 8 QUARANTENA, 9 COMPLETATO, 10 INTERROTTO
STATUS_ATTIVO = 1
STATUS_IN_RITARDO = 2
STATUS_BLOCCATO = 3
STATUS_PIANIFICATO = 4
STATUS_DIPENDENTE = 5
STATUS_DELEGATO = 6
STATUS_IN_LISTA = 7
STATUS_QUARANTENA = 8
STATUS_COMPLETATO = 9
STATUS_INTERROTTO = 10

CLOSED_STATUSES = {STATUS_QUARANTENA, STATUS_COMPLETATO, STATUS_INTERROTTO}
# chiudere un ramo (branch_closed_status) non ammette COMPLETATO: un ramo intero non si
# "completa" chiudendolo dall'alto senza passare dalle sue foglie (che restano APERTO,
# invariate) — avrebbe poco senso dichiararlo finito quando magari nessuna foglia lo è
# davvero. Resta un'operazione di sola visibilità/temporanea sospensione del sottoalbero.
BRANCH_CLOSED_STATUSES = {STATUS_QUARANTENA, STATUS_INTERROTTO}

DELEGATION_IN_ATTESA = "in_attesa"
DELEGATION_ACCETTATA = "accettata"

# centro notifiche (tabella notifications): tipo -> messaggio mostrato all'utente
NOTIFICATION_MESSAGES = {
    "delega_ricevuta": "Delega ricevuta",
    "delega_accettata": "Delega accettata",
    "delega_rifiutata": "Delega rifiutata",
    "delega_interrotta": "Delega interrotta",
    "delega_annullata": "Delega annullata",
    "deadline_posticipata": "Deadline posticipata",
    "deadline_anticipata": "Deadline anticipata",
    "attivita_completata": "Attività completata",
    "attivita_interrotta": "Attività interrotta",
    "attivita_riaperta": "Attività riaperta",
    "completamento_accettato": "Completamento accettato",
    "completamento_rifiutato": "Completamento rifiutato",
    "nota": "Nuovo messaggio",
}
NOTIFICATIONS_LIMIT = 500  # quante, dalla più recente, ne mostra la tendina
# avvisi che riguardano lo stesso parametro di un task: entro questa finestra dall'ultima
# modifica dello stesso utente, la nuova notifica sostituisce la precedente
NOTIFICATION_OVERWRITE_SECONDS = 30
DEADLINE_NOTIFICATIONS = ("deadline_posticipata", "deadline_anticipata")
STATE_NOTIFICATIONS = ("attivita_completata", "attivita_interrotta", "attivita_riaperta")
# avvisi che chiedono una decisione a chi li riceve (accettare/rifiutare la delega,
# confermare/rifiutare il completamento): finché non la prende restano da leggere, e dopo
# questo tempo la tendina li mostra in rosso
DECISION_OVERDUE_HOURS = 24
# condizione calcolata, mai salvata: vale sull'avviso `n` solo se la decisione è ancora aperta
# e solo sul più recente del suo tipo per quel task (una delega ritirata e rifatta ne lascia due)
PENDING_DECISION_SQL = """
    EXISTS (
        SELECT 1 FROM tasks d
        WHERE d.id = n.task_id AND (
            (n.type = 'delega_ricevuta' AND d.executor_user_id = n.user_id
             AND d.delegation_status = 'in_attesa')
            OR (n.type = 'attivita_completata' AND d.committente_user_id = n.user_id
                AND d.completion_pending = 1)
        )
    ) AND NOT EXISTS (
        SELECT 1 FROM notifications later
        WHERE later.user_id = n.user_id AND later.task_id = n.task_id
          AND later.type = n.type AND later.id > n.id
    )
"""

# Vista "Carico di lavoro" (Fase 5): parametro medio unico per tutti gli utenti — non ancora
# personalizzabile per esecutore, vedi CLAUDE.md/discussione di progetto per i piani futuri.
CAPACITA_PRODUTTIVA_MEDIA = 0.6
# pavimento minimo per il tempo disponibile (in giorni lavorativi equivalenti): senza di
# questo, EX == DL in un giorno di weekend produrrebbe 0 giorni lavorativi disponibili e
# quindi una divisione per zero — 1 ora è un compromesso che tiene il numero finito e
# comunque molto alto, senza dover gestire un caso speciale "non calcolabile"
TEMPO_DISPONIBILE_MINIMO_GIORNI = 1 / 24

# expired non può essere una colonna GENERATED in SQLite perché date('now')
# e' considerata non-deterministica: va calcolata in ogni query.
# Ha senso solo per i task APERTI (i CHIUSI sono terminati).
EXPIRED_SQL = """
       CASE WHEN t.deadline IS NOT NULL
                 AND date('now', 'localtime') >= t.deadline
                 AND t.label = 'APERTO'
            THEN 1 ELSE 0 END AS expired
"""

# preavviso: 7 giorni prima della deadline, stesso ambito di validità di EXPIRED_SQL (solo
# APERTI). Non esclude l'intervallo già scaduto (Data >= DL): il frontend dà priorità al
# badge di scadenza vera e propria quando entrambi risulterebbero veri.
DEADLINE_APPROACHING_SQL = """
       CASE WHEN t.deadline IS NOT NULL
                 AND date('now', 'localtime') >= date(t.deadline, '-7 days')
                 AND t.label = 'APERTO'
            THEN 1 ELSE 0 END AS deadline_approaching
"""


@app.route("/")
def index():
    return render_template("index.html", version=VERSION, version_date=VERSION_DATE)


# ---------------------------------------------------------------------------
# Autenticazione: sessione a cookie firmato (flask.session), nessun token. Ogni
# route (tranne login/logout/index/static) richiede una sessione valida; la
# visibilità dei task si ferma a "solo quelli creati dall'utente corrente" —
# niente delega/superuser ancora (arrivano in fasi successive).
# ---------------------------------------------------------------------------

PUBLIC_ENDPOINTS = {"index", "login", "logout", "static"}


@app.before_request
def require_login():
    if request.endpoint is None or request.endpoint in PUBLIC_ENDPOINTS:
        return None
    # token API personale (connettore MCP di Claude, vedi manage_users.py create-token):
    # alternativa al cookie di sessione, SOLO per richieste in lettura. Il token identifica
    # l'utente esattamente come il login, quindi ogni route continua a filtrare per
    # current_user_id() senza saperne nulla; la sola lettura è imposta qui, una volta, per
    # tutte le route — un client AI non può modificare dati nemmeno per errore
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[len("Bearer "):].strip()
        user = query_one(
            "SELECT id, api_token_can_write FROM users WHERE api_token_hash = ?", [hash_api_token(token)]
        ) if token else None
        if user is None:
            return {"error": "Token non valido"}, 401
        # due sole eccezioni alla sola lettura:
        # - POST /mcp stesso (server MCP, leaf_mcp_server.py), l'ingresso del connettore;
        # - le scritture che un tool di /mcp inoltra internamente alla route vera
        #   (g.mcp_internal_write, impostabile solo da codice del server, mai da una
        #   richiesta esterna), e solo per utenti abilitati (grant-token-write)
        if request.method not in ("GET", "HEAD") and request.endpoint != MCP_ENDPOINT:
            if not (getattr(g, "mcp_internal_write", False) and user["api_token_can_write"]):
                return {"error": "Il token API consente solo la lettura"}, 403
        g.api_user_id = user["id"]
        return None
    if request.endpoint == MCP_ENDPOINT:
        # /mcp solo con token, mai con il cookie: una pagina web aperta nel browser non deve
        # poter usare la sessione dell'utente per chiamare i tool
        return {"error": "Serve un token API (Authorization: Bearer)"}, 401
    if "user_id" not in session:
        return {"error": "Non autenticato"}, 401


def current_user_id():
    api_user_id = getattr(g, "api_user_id", None)
    return api_user_id if api_user_id is not None else session["user_id"]


def current_username():
    row = query_one("SELECT username FROM users WHERE id = ?", [current_user_id()])
    return row["username"] if row else "?"


def require_owned_task(task_id):
    """Come get_task, ma torna None sia se il task non esiste sia se esiste ma è di
    un altro utente — le due situazioni devono produrre la stessa risposta (404) per
    non rivelare l'esistenza di nodi altrui."""
    task = get_task(task_id)
    if task is None or task["owner_id"] != current_user_id():
        return None
    return task


def get_owned_note(note_id):
    return query_one(
        """
        SELECT n.* FROM notes n JOIN tasks t ON t.id = n.task_id
        WHERE n.id = ? AND t.owner_id = ?
        """,
        [note_id, current_user_id()],
    )


def get_owned_checklist_item(item_id):
    return query_one(
        """
        SELECT c.* FROM checklist_items c JOIN tasks t ON t.id = c.task_id
        WHERE c.id = ? AND t.owner_id = ?
        """,
        [item_id, current_user_id()],
    )


def get_owned_planning_block(block_id):
    return query_one(
        """
        SELECT pb.* FROM planning_blocks pb JOIN tasks t ON t.id = pb.task_id
        WHERE pb.id = ? AND t.owner_id = ?
        """,
        [block_id, current_user_id()],
    )


def require_visible_task(task_id):
    """Come require_owned_task, ma include anche il committente di un task delegato
    (sola lettura + Messaggi): usata solo dove la visibilità del committente deve estendersi
    oltre il filtro owner-only standard."""
    task = get_task(task_id)
    if task is None or (task["owner_id"] != current_user_id() and task["committente_user_id"] != current_user_id()):
        return None
    return task


def require_movable_task(task_id):
    """Chi può riposizionare un nodo nell'albero (PATCH .../parent). Un task NON delegato
    segue la regola normale (solo l'owner). Un task delegato internamente ANCORATO nell'albero
    del committente (il suo genitore attuale appartiene a lui) può essere spostato SOLO dal
    committente, mai dall'esecutore: l'esecutore lo vede comunque come una radice nel proprio
    albero (il vero padre, del committente, non gli è visibile), quindi spostarlo fra i propri
    rami lo scollegherebbe dalla struttura/progetto del committente senza alcun beneficio — e
    potrebbe fargli perdere in silenzio un codice progetto ereditato dal ramo originale.

    Un "ticket" (delegato ma senza un genitore che appartiene al committente — o non l'ha mai
    avuto, creato senza casa nell'albero, o l'esecutore l'ha già incorporato altrove) non ha
    invece nessuna struttura del committente da proteggere: è l'esecutore a poterlo spostare
    liberamente nel proprio albero, esattamente come farebbe con un proprio nodo.

    Un superuser bypassa tutte queste regole: può riposizionare qualunque nodo di qualunque
    utente (stessa idea di "SUPERUSER vede tutto il DB" e del bypass già in delete_task) — è
    la valvola di sicurezza per fondere manualmente due progetti paralleli che il committente
    o l'esecutore hanno creato per errore senza accorgersene."""
    task = get_task(task_id)
    if task is None:
        return None
    if current_user_is_superuser():
        return task
    if task["committente_user_id"] is not None:
        parent_owner_id = None
        if task["parent_id"] is not None:
            parent = query_one("SELECT owner_id FROM tasks WHERE id = ?", [task["parent_id"]])
            parent_owner_id = parent["owner_id"] if parent else None
        if parent_owner_id != task["committente_user_id"]:
            return task if task["executor_user_id"] == current_user_id() else None
        # banana agganciata: il committente sposta la sua posizione (parent_id), l'esecutore
        # la propria (executor_parent_id, vedi move_task) — ognuno nel proprio albero
        if task["ticket_owner_id"] is not None and task["executor_user_id"] == current_user_id():
            return task
        return task if task["committente_user_id"] == current_user_id() else None
    return task if task["owner_id"] == current_user_id() else None


def get_visible_message(message_id):
    """Il messaggio, se il suo task è visibile all'utente (owner o committente) e se non è
    stato eliminato."""
    return query_one(
        """
        SELECT m.*, COALESCE(u.username, m.author_name, '?') AS author
        FROM messages m
        JOIN tasks t ON t.id = m.task_id
        LEFT JOIN users u ON u.id = m.author_id
        WHERE m.id = ? AND m.deleted_at IS NULL AND (t.owner_id = ? OR t.committente_user_id = ?)
        """,
        [message_id, current_user_id(), current_user_id()],
    )


@app.route("/login", methods=["POST"])
def login():
    data = request.get_json() or {}
    username = data.get("username")
    password = data.get("password")
    user = query_one("SELECT * FROM users WHERE username = ?", [username]) if username else None
    if user is None or not check_password_hash(user["password_hash"], password or ""):
        # stesso messaggio per utente inesistente o password errata: non si rivela quale dei due
        return {"error": "Credenziali non valide"}, 401
    session.clear()
    session["user_id"] = user["id"]
    session.permanent = True
    return {
        "id": user["id"],
        "username": user["username"],
        "is_superuser": bool(user["is_superuser"]),
        "can_set_project_code": bool(user["can_set_project_code"]),
    }


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return {"status": "ok"}


@app.route("/me", methods=["GET"])
def me():
    user = query_one(
        "SELECT id, username, is_superuser, can_set_project_code FROM users WHERE id = ?", [current_user_id()]
    )
    return {
        "id": user["id"],
        "username": user["username"],
        "is_superuser": bool(user["is_superuser"]),
        "can_set_project_code": bool(user["can_set_project_code"]),
    }


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def validate_title(title):
    if not title or not title.strip():
        raise ValueError("Titolo mancante")
    if len(title) > 60:
        raise ValueError("Titolo troppo lungo (max 60 caratteri)")
    return title


def validate_checklist_description(description):
    if not description or not description.strip():
        raise ValueError("Descrizione mancante")
    if len(description) > 60:
        raise ValueError("Descrizione troppo lunga (max 60 caratteri)")
    return description


def validate_minutes(value, field_name):
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{field_name} deve essere un numero di minuti")
    if value < 0 or value > 1440:
        raise ValueError(f"{field_name} deve essere fra 0 e 1440")
    return value


def validate_description(description):
    if description is None:
        return None
    if len(description) > 1000:
        raise ValueError("Descrizione troppo lunga (max 1000 caratteri)")
    return description


def validate_date(value, field_name):
    if value is None:
        return None
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{field_name} deve essere una data in formato YYYY-MM-DD")
    return value


def validate_status(value):
    if value is None:
        return None
    if not isinstance(value, int) or value < 1 or value > 10:
        raise ValueError(f"Status non valido: {value}")
    return value


def validate_assegnato(value):
    if value is None or value == "":
        return None
    if len(value) > 20:
        raise ValueError("Assegnato troppo lungo (max 20 caratteri)")
    return value


def validate_label(value):
    if value is None:
        return None
    if value not in ("APERTO", "CHIUSO"):
        raise ValueError(f"Label non valida: {value}")
    return value


def validate_estimated_days(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Tempo stimato deve essere un numero")
    if value <= 0:
        raise ValueError("Tempo stimato deve essere maggiore di zero")
    return round(value, 1)


PROJECT_CODE_RE = re.compile(r"^\d{3}-20\d{2}$")


def validate_project_code(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not PROJECT_CODE_RE.match(value):
        raise ValueError("Codice progetto non valido: formato richiesto XXX-20AA, solo numeri")
    return value


def current_user_can_set_project_code():
    user = query_one("SELECT can_set_project_code FROM users WHERE id = ?", [current_user_id()])
    return bool(user and user["can_set_project_code"])


def current_user_is_superuser():
    user = query_one("SELECT is_superuser FROM users WHERE id = ?", [current_user_id()])
    return bool(user and user["is_superuser"])


def find_project_code_owner_username(project_code, exclude_task_id=None):
    """Unica query che attraversa deliberatamente i confini di owner_id: la segnalazione
    "codice già usato da [utente]" richiede di vedere chi, fra TUTTI gli utenti, ha già
    quel codice — è l'eccezione esplicitamente voluta dalla specifica, non una dimenticanza
    del filtro per-owner applicato ovunque altrove."""
    # il progetto ha un solo owner: se la radice stessa è delegata resta il committente
    query = (
        "SELECT u.username FROM tasks t JOIN users u ON u.id = COALESCE(t.committente_user_id, t.owner_id) "
        "WHERE t.project_code = ?"
    )
    args = [project_code]
    if exclude_task_id is not None:
        query += " AND t.id != ?"
        args.append(exclude_task_id)
    row = query_one(query, args)
    return row["username"] if row else None


class ProjectCodes:
    """Codice progetto effettivo di ogni nodo. Il codice sta scritto solo sulla radice del
    progetto; un task delegato (o una banana) "se lo porta dietro" perché il suo parent_id
    resta nell'albero del committente: basta risalirlo, ignorando deliberatamente
    ownership/visibilità. Mai memorizzato: se il progetto cambia codice, lo segue da solo."""

    def __init__(self):
        self.rows = {
            r["id"]: r for r in query_db(
                "SELECT id, parent_id, executor_parent_id, executor_user_id, project_code FROM tasks"
            )
        }
        self._inner = {}

    def origin(self, task_id):
        """Il codice che il task ha di suo, dal lato di chi lo ha creato/delegato."""
        row = self.rows.get(task_id)
        if row is None:
            return None
        return row["project_code"] if row["parent_id"] is None else self.inner(row["parent_id"])

    def inner(self, task_id):
        """Il codice nell'albero di chi possiede il nodo: una banana senza codice sistemata
        dall'esecutore in un proprio progetto prende (per lui e per i suoi discendenti) il
        codice di quel progetto."""
        if task_id not in self._inner:
            self._inner[task_id] = None  # guardia contro eventuali cicli
            code = self.origin(task_id)
            row = self.rows.get(task_id)
            if code is None and row is not None and row["executor_parent_id"] is not None:
                code = self.inner(row["executor_parent_id"])
            self._inner[task_id] = code
        return self._inner[task_id]

    def for_viewer(self, task, viewer_id):
        return self.inner(task["id"]) if task["owner_id"] == viewer_id else self.origin(task["id"])


def conflicting_received_codes(rows, code, moved_id=None):
    """Fra i nodi `rows` (un sottoalbero dell'utente corrente), le banane ricevute con un
    codice progetto diverso da `code`: non possono stare in un albero con quel codice.
    `moved_id`: il nodo che si sta spostando, da controllare anche se non è ancora sistemato."""
    if code is None:
        return []
    codes = ProjectCodes()
    return [
        (t, codes.origin(t["id"])) for t in rows
        if t["executor_user_id"] == current_user_id()
        and (t["executor_parent_id"] is not None or t["id"] == moved_id)
        and executor_has_own_position(t)
        and codes.origin(t["id"]) not in (None, code)
    ]


def enforce_open_task_rules(fields, execution_date, deadline, assegnato, dependency_ids):
    """Regole 1-5 per un task APERTO. Ritorna execution_date (eventualmente auto-riempita)."""
    if execution_date is not None and deadline is None:
        raise ValueError("Impostando la data di esecuzione è necessario impostare anche la deadline")
    if deadline is not None and execution_date is None:
        execution_date = date.today().isoformat()
        fields["execution_date"] = execution_date
    if execution_date is not None and deadline is not None and deadline < execution_date:
        raise ValueError("La deadline non può essere precedente alla data di esecuzione")
    if assegnato and (execution_date is None or deadline is None):
        raise ValueError("Per assegnare il task servono prima data di esecuzione e deadline")
    return execution_date


def _compute_open_status_base(execution_date, deadline, assegnato, dep_statuses, today):
    """Calcola lo status di un task APERTO. Nessuna ricorsione: dep_statuses
    sono valori già memorizzati (uno stato 'risolvente' è sempre 9/10, scritto a mano
    su un task CHIUSO, mai un valore da ricalcolare a sua volta).

    L'assegnatario ha priorità sulle dipendenze non risolte: un task assegnato segue
    sempre il binario DELEGATO/IN RITARDO in base alla sola deadline (come se non avesse
    dipendenze), anche con dipendenze ancora aperte — CH5 e CH6 della tabella dei casi
    producono lo stesso status."""
    has_deps = bool(dep_statuses)
    deps_resolved = (
        has_deps
        and any(s == STATUS_COMPLETATO for s in dep_statuses)
        and all(s in (STATUS_COMPLETATO, STATUS_INTERROTTO) for s in dep_statuses)
    )
    effective_dp = has_deps and not deps_resolved

    if execution_date is None:
        return STATUS_DIPENDENTE if effective_dp else STATUS_IN_LISTA

    if assegnato:
        return STATUS_IN_RITARDO if today >= deadline else STATUS_DELEGATO

    if effective_dp:
        if today < execution_date:
            return STATUS_PIANIFICATO
        if today < deadline:
            return STATUS_DIPENDENTE
        return STATUS_BLOCCATO
    # task semplice, senza assegnatario né dipendenze attive: appena raggiunta
    # la data di esecuzione diventa ATTIVO
    if today < execution_date:
        return STATUS_PIANIFICATO
    return STATUS_ATTIVO


def compute_open_status(execution_date, deadline, assegnato, dep_statuses, today, is_delegated_internally=False):
    """Wrapper su _compute_open_status_base: per un task delegato internamente (owner
    corrente = esecutore) la progressione di stato resta quella normale, ma una volta
    superata la deadline lo stato passa comunque a IN RITARDO — a differenza della delega
    esterna (`assegnato`), che segue invece il binario DELEGATO/IN RITARDO invariato."""
    status = _compute_open_status_base(execution_date, deadline, assegnato, dep_statuses, today)
    if is_delegated_internally:
        if deadline is not None and today >= deadline and status != STATUS_IN_RITARDO:
            status = STATUS_IN_RITARDO
    return status


def resolve_dependency_status(dep_id, tasks_by_id, children_by_parent, cache):
    """Status 'effettivo' di una dipendenza ai fini della risoluzione: per una foglia è il
    suo status reale; per un ramo si calcola ricorsivamente dai figli (foglie o rami), con
    la stessa regola: risolto (COMPLETATO/INTERROTTO, quarantena esclusa) solo se TUTTI i
    figli sono risolti, COMPLETATO se almeno uno di essi lo è davvero. Nessun controllo
    cicli necessario: si cammina solo lungo parent_id, che è sempre un albero."""
    if dep_id in cache:
        return cache[dep_id]
    task = tasks_by_id[dep_id]
    if task["children_count"] == 0:
        return task["status"]
    child_statuses = [
        resolve_dependency_status(c["id"], tasks_by_id, children_by_parent, cache)
        for c in children_by_parent.get(dep_id, [])
    ]
    resolved_all = bool(child_statuses) and all(s in (STATUS_COMPLETATO, STATUS_INTERROTTO) for s in child_statuses)
    if not resolved_all:
        result = None
    elif any(s == STATUS_COMPLETATO for s in child_statuses):
        result = STATUS_COMPLETATO
    else:
        result = STATUS_INTERROTTO
    cache[dep_id] = result
    return result


def compute_estimated_days_rollup(node_id, tasks_by_id, children_by_parent, cache, exclude_in_lista=False):
    """Tempo stimato 'effettivo' di un nodo: per una foglia è il suo valore proprio, ma solo
    se è attiva (label APERTO — una foglia CHIUSA è esclusa dal calcolo di qualsiasi
    antenato, anche se il suo valore resta salvato e visibile su se stessa); per un ramo è
    la somma ricorsiva del tempo stimato dei figli attivi (foglie APERTE o altri rami — un
    ramo non ha mai una label propria, quindi conta sempre come "attivo" ai fini di questo
    calcolo). Una foglia delegata (esterna via `assegnato`, o interna via
    `executor_user_id`) è esclusa dal calcolo esattamente come una foglia CHIUSA: il tempo
    stimato passa sotto la responsabilità dell'esecutore, non è più "nostro" da sommare.

    `exclude_in_lista=True` (usato solo dalla Vista Carico di lavoro, non dal "Tempo stimato"
    generico mostrato su un ramo in Albero/Foglie) esclude anche le foglie in stato IN LISTA
    (nessuna data di esecuzione ancora impostata): un task non ancora pianificato non deve
    gonfiare il carico di lavoro *odierno*, anche se ha già una stima. Richiede che
    `t["status"]` sia già stato calcolato sulle righe (vedi il loop status prima del rollup).

    Se anche un solo figlio attivo (foglia aperta o ramo) non ha un valore determinato —
    foglia senza stima, o ramo il cui calcolo è a sua volta indeterminato — l'intero nodo
    risulta indeterminato: niente somma parziale che ignora i "buchi", l'intera stima sale
    come "---" fino a dove serve. Se invece un ramo non ha NESSUN figlio attivo (tutti i
    suoi figli sono foglie chiuse, delegate o in lista — un ramo figlio non è mai escluso da
    questo filtro, quindi è l'unico modo in cui active_children può risultare vuoto), il suo
    lavoro residuo è 0, non indeterminato: altrimenti un singolo sotto-ramo già interamente
    concluso in un angolo del progetto azzererebbe a "—" la stima dell'intero progetto, anche
    con tutte le foglie ancora aperte regolarmente stimate."""
    if node_id in cache:
        return cache[node_id]
    task = tasks_by_id[node_id]
    if task["children_count"] == 0:
        result = task["estimated_days"] if task["label"] == "APERTO" else None
        cache[node_id] = result
        return result

    active_children = [
        c for c in children_by_parent.get(node_id, [])
        if not (
            (c["children_count"] == 0 and (
                c["label"] != "APERTO"
                or c["assegnato"]
                or c["executor_user_id"]
                or (exclude_in_lista and c.get("status") == STATUS_IN_LISTA)
            ))
            # un ramo marcato "chiuso" (branch_closed_status) non contribuisce più al rollup
            # del suo genitore: le sue foglie restano APERTO ma sono amministrativamente
            # sospese, esattamente come una foglia chiusa/delegata qui sopra
            or (c["children_count"] > 0 and c["branch_closed_status"] is not None)
        )
    ]
    if not active_children:
        result = 0.0
    else:
        total = 0.0
        for child in active_children:
            child_value = compute_estimated_days_rollup(child["id"], tasks_by_id, children_by_parent, cache, exclude_in_lista)
            if child_value is None:
                result = None
                break
            total += child_value
        else:
            result = round(total, 1)
    cache[node_id] = result
    return result


def compute_estimated_days_rollup_unscoped(node_id):
    """Stessa identica logica di compute_estimated_days_rollup, ma cammina nel database
    reale invece che nella sola porzione di albero visibile al viewer corrente (interroga il
    db a ogni livello invece di usare children_by_parent). Serve per il rollup di un ramo
    delegato internamente che il committente vede: l'esecutore può trasformarlo in un ramo
    con propri figli, ma quei figli non compaiono mai in GET /tasks per il committente (sono
    di un altro owner), quindi children_by_parent per lui sarebbe sempre vuoto e il rollup
    "in memoria" darebbe sempre '—' anche quando l'esecutore ha regolarmente stimato i suoi
    figli. Usata solo per questi nodi di confine (pochi per richiesta), non nel percorso
    normale — il costo di query ripetute qui non è un problema a questa scala."""
    row = query_one(
        """
        SELECT id, label, estimated_days, assegnato, executor_user_id,
               (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = tasks.id) AS children_count
        FROM tasks WHERE id = ?
        """,
        [node_id],
    )
    if row is None:
        return None
    if row["children_count"] == 0:
        return row["estimated_days"] if row["label"] == "APERTO" else None

    children = query_db(
        """
        SELECT id, label, assegnato, executor_user_id, branch_closed_status,
               (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = tasks.id) AS children_count
        FROM tasks WHERE parent_id = ?
        """,
        [node_id],
    )
    active_children = [
        c for c in children
        if not (
            (c["children_count"] == 0 and (c["label"] != "APERTO" or c["assegnato"] or c["executor_user_id"]))
            or (c["children_count"] > 0 and c["branch_closed_status"] is not None)
        )
    ]
    if not active_children:
        return 0.0  # tutti i figli chiusi/delegati: lavoro residuo nullo, non indeterminato
    total = 0.0
    for child in active_children:
        child_value = compute_estimated_days_rollup_unscoped(child["id"])
        if child_value is None:
            return None
        total += child_value
    return round(total, 1)


def compute_avanzamento(execution_date, deadline):
    """Percentuale di avanzamento *temporale* (non basato sul completamento delle foglie):
    quanta parte della finestra EX→DL è già trascorsa oggi. Richiede EX definita, altrimenti
    None (mostrato '—' dal frontend). Troncata a [0, 100]: un task non ancora iniziato o già
    in ritardo non deve mostrare percentuali fuori scala. Vale sia per una foglia (le sue
    date proprie) sia per un ramo/progetto (le sue date, già un rollup salvato dei figli —
    stessa funzione, nessun caso speciale)."""
    if not execution_date:
        return None
    today = date.today()
    ex = date.fromisoformat(execution_date)
    if not deadline or deadline == execution_date:
        return 100.0 if today >= ex else 0.0
    dl = date.fromisoformat(deadline)
    frac = (today - ex).days / (dl - ex).days
    return round(min(max(frac, 0.0), 1.0) * 100, 1)


def count_business_days(start_date, end_date):
    """Numero di giorni lavorativi (lun-ven) nell'intervallo [start_date, end_date], inclusi
    entrambi gli estremi. 0 se end_date precede start_date."""
    if end_date < start_date:
        return 0
    total_days = (end_date - start_date).days + 1
    full_weeks, remainder = divmod(total_days, 7)
    business_days = full_weeks * 5
    for i in range(remainder):
        if (start_date + timedelta(days=full_weeks * 7 + i)).weekday() < 5:
            business_days += 1
    return business_days


def _leaf_is_schedulable(node):
    """Foglia aperta, con stima e date proprie, non IN LISTA — condizione comune a
    _leaf_carico_lavoro e a collect_active_leaves: una foglia CHIUSA, delegata (il chiamante
    la esclude già prima di ricorrere, vedi compute_carico_lavoro_rollup/collect_active_leaves),
    IN LISTA o senza stima/date non pesa mai nel carico di lavoro."""
    return (
        node["label"] == "APERTO"
        and node["status"] != STATUS_IN_LISTA
        and node["estimated_days"] is not None
        and bool(node["execution_date"])
        and bool(node["deadline"])
    )


def _leaf_plateau_value(node):
    """Altezza costante (%) del carico di una foglia programmabile per tutta la sua finestra
    EX-DL (giorni lavorativi, weekend esclusi dal tempo disponibile) — non dipende da quale
    giorno sia "oggi", solo dalla stima e dalla durata lavorativa della finestra: usata sia
    per il carico odierno (_leaf_carico_lavoro, zero se oggi è fuori dalla finestra) sia per
    il grafico storico (collect_active_leaves, che manda al frontend l'intera finestra)."""
    ex = date.fromisoformat(node["execution_date"])
    dl = date.fromisoformat(node["deadline"])
    giorni_disponibili = count_business_days(ex, dl)
    tempo_disponibile = max(
        giorni_disponibili * CAPACITA_PRODUTTIVA_MEDIA,
        TEMPO_DISPONIBILE_MINIMO_GIORNI,
    )
    return round(node["estimated_days"] / tempo_disponibile * 100, 1)


def _leaf_carico_lavoro(node, today):
    """Base della ricorsione di compute_carico_lavoro_rollup: il carico costante di UNA
    foglia, diverso da zero solo nei giorni della sua finestra EX-DL — 0.0 se non è
    programmabile (vedi _leaf_is_schedulable) o se oggi è fuori dalla finestra (prima di EX o
    dopo DL: il carico non deve né crescere approssimandosi alla deadline né restare acceso a
    tempo indefinito dopo che la finestra pianificata è terminata)."""
    if not _leaf_is_schedulable(node):
        return 0.0
    ex = date.fromisoformat(node["execution_date"])
    dl = date.fromisoformat(node["deadline"])
    if not (ex <= today <= dl):
        return 0.0
    return _leaf_plateau_value(node)


def collect_active_leaves(node_id, tasks_by_id, children_by_parent):
    """Foglie attive (programmabili, non delegate a qualunque livello di annidamento) nel
    sottoalbero di node_id, con i soli campi che servono al grafico storico del carico
    (render_workload_chart.js): ciascuna pesa nel grafico solo nei giorni della propria
    finestra EX-DL con l'altezza costante `value`, mai spalmata sull'intera durata del
    progetto — stessa identica regola di compute_carico_lavoro_rollup, di cui questa è la
    versione "elenca le foglie" invece di "sommane il carico odierno"."""
    node = tasks_by_id[node_id]
    children = children_by_parent.get(node_id, [])
    if not children:
        if not _leaf_is_schedulable(node):
            return []
        return [{
            "execution_date": node["execution_date"],
            "deadline": node["deadline"],
            "value": _leaf_plateau_value(node),
        }]
    leaves = []
    for child in children:
        if child["executor_user_id"] is not None or child["assegnato"]:
            continue
        # ramo marcato "chiuso" (branch_closed_status): fuori anche dal grafico storico,
        # stessa esclusione di compute_carico_lavoro_rollup di cui questa è la versione
        # "elenca le foglie"
        if child["children_count"] > 0 and child["branch_closed_status"] is not None:
            continue
        leaves.extend(collect_active_leaves(child["id"], tasks_by_id, children_by_parent))
    return leaves


def compute_carico_lavoro_rollup(node_id, tasks_by_id, children_by_parent, cache, today=None):
    """Carico di lavoro *odierno* (%) di un nodo. Per una foglia, `_leaf_carico_lavoro`. Per
    un ramo, la somma ricorsiva del carico dei figli — MAI il tempo stimato totale diviso
    per la durata dell'intera finestra del progetto (quella formula assumeva un ritmo
    costante su tutto l'arco del progetto, che cresceva in modo scorretto quando le finestre
    dei singoli task erano più brevi o sfalsate rispetto a quella complessiva). Un figlio
    delegato è escluso dalla somma a qualunque livello di annidamento, anche se è diventato a
    sua volta un ramo (il suo carico appartiene interamente alla voce dell'esecutore in
    get_workload, non va contato due volte)."""
    if node_id in cache:
        return cache[node_id]
    if today is None:
        today = date.today()
    node = tasks_by_id[node_id]
    children = children_by_parent.get(node_id, [])
    if not children:
        result = _leaf_carico_lavoro(node, today)
    else:
        total = 0.0
        for child in children:
            if child["executor_user_id"] is not None or child["assegnato"]:
                continue
            # ramo marcato "chiuso" (branch_closed_status): sospeso dal calcolo del carico
            # odierno, esattamente come un figlio delegato qui sopra
            if child["children_count"] > 0 and child["branch_closed_status"] is not None:
                continue
            total += compute_carico_lavoro_rollup(child["id"], tasks_by_id, children_by_parent, cache, today)
        result = round(total, 1)
    cache[node_id] = result
    return result


def compute_carico_lavoro_rollup_unscoped(node_id, today=None):
    """Stessa logica di compute_carico_lavoro_rollup, ma cammina nel database reale invece
    che nella sola porzione di albero visibile al viewer corrente — stesso motivo di
    compute_estimated_days_rollup_unscoped: un ramo delegato internamente che il committente
    vede può avere figli reali (di un altro owner) mai presenti in GET /tasks per lui, quindi
    children_by_parent per lui sarebbe sempre vuoto.
    Semplificazione accettata: a differenza di _leaf_is_schedulable, non esclude le foglie
    IN LISTA (bloccate da dipendenze non risolte), perché richiederebbe di ricostruire anche
    la risoluzione delle dipendenze fuori dall'albero visibile al committente — un confine
    raro (delega interna trasformata in ramo, con dentro una foglia ulteriormente bloccata da
    dipendenze) per cui questa foglia può risultare leggermente sovrastimata."""
    if today is None:
        today = date.today()
    row = query_one(
        """
        SELECT id, label, execution_date, deadline, estimated_days,
               (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = tasks.id) AS children_count
        FROM tasks WHERE id = ?
        """,
        [node_id],
    )
    if row is None:
        return 0.0
    if row["children_count"] == 0:
        if row["label"] != "APERTO" or row["estimated_days"] is None or not row["execution_date"] or not row["deadline"]:
            return 0.0
        ex = date.fromisoformat(row["execution_date"])
        dl = date.fromisoformat(row["deadline"])
        if not (ex <= today <= dl):
            return 0.0
        return _leaf_plateau_value(row)

    children = query_db(
        """
        SELECT id, assegnato, executor_user_id, branch_closed_status,
               (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = tasks.id) AS children_count
        FROM tasks WHERE parent_id = ?
        """,
        [node_id],
    )
    total = 0.0
    for child in children:
        if child["executor_user_id"] is not None or child["assegnato"]:
            continue
        if child["children_count"] > 0 and child["branch_closed_status"] is not None:
            continue
        total += compute_carico_lavoro_rollup_unscoped(child["id"], today)
    return round(total, 1)


def has_cycle_from(start_id, graph):
    visiting, visited = set(), set()

    def dfs(node):
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for nxt in graph.get(node, ()):
            if dfs(nxt):
                return True
        visiting.discard(node)
        visited.add(node)
        return False

    return dfs(start_id)


def validate_dependencies(task_id, dependency_ids):
    """Verifica che i target esistano e che l'insieme di dipendenze non crei un ciclo
    (anche indiretto). `task_id` è None per un task appena creato (nessun ciclo possibile)."""
    if not dependency_ids:
        return
    if task_id is not None and task_id in dependency_ids:
        raise ValueError("Un task non può dipendere da se stesso")

    # target ammessi: i propri task e quelli che si sono delegati (il committente può far
    # aspettare a un suo task il lavoro delegato, anche se ora l'owner è l'esecutore)
    existing_ids = {
        r["id"] for r in query_db(
            f"SELECT id FROM tasks WHERE (owner_id = ? OR committente_user_id = ?) "
            f"AND id IN ({','.join('?' * len(dependency_ids))})",
            [current_user_id(), current_user_id(), *dependency_ids],
        )
    }
    # una dipendenza già presente resta ammessa anche se il target non è (più) dell'utente:
    # la foglia delegata che dipende da un task del committente, o un task del committente che
    # dipende da una sua foglia ora delegata. Salvare il form le conserva (o le toglie, se
    # omesse); se ne possono aggiungere di nuove solo verso task propri
    if task_id is not None:
        existing_ids |= set(get_dependency_ids(task_id))
    missing = set(dependency_ids) - existing_ids
    if missing:
        raise ValueError(f"Dipendenza inesistente: {', '.join(map(str, missing))}")

    if task_id is None:
        return  # nodo nuovo: non può ancora far parte di un ciclo

    ancestor_ids = {
        r["id"] for r in query_db(
            """
            WITH RECURSIVE ancestors(id, parent_id) AS (
                SELECT id, parent_id FROM tasks WHERE id = ?
                UNION ALL
                SELECT t.id, t.parent_id FROM tasks t JOIN ancestors a ON t.id = a.parent_id
            )
            SELECT id FROM ancestors
            """,
            [task_id],
        )
    } - {task_id}
    bad_ancestors = set(dependency_ids) & ancestor_ids
    if bad_ancestors:
        raise ValueError("Non puoi dipendere da un nodo antenato")

    rows = query_db("SELECT task_id, depends_on_id FROM task_dependencies WHERE task_id != ?", [task_id])
    graph = {}
    for r in rows:
        graph.setdefault(r["task_id"], []).append(r["depends_on_id"])
    graph[task_id] = list(dependency_ids)

    if has_cycle_from(task_id, graph):
        raise ValueError("Questa dipendenza creerebbe un ciclo (anche indiretto)")


def replace_dependencies_statements(task_id, dependency_ids):
    statements = [("DELETE FROM task_dependencies WHERE task_id = ?", (task_id,))]
    for dep_id in dependency_ids:
        statements.append((
            "INSERT INTO task_dependencies (task_id, depends_on_id) VALUES (?, ?)",
            (task_id, dep_id),
        ))
    return statements


def get_dependency_ids(task_id):
    rows = query_db("SELECT depends_on_id FROM task_dependencies WHERE task_id = ?", [task_id])
    return [r["depends_on_id"] for r in rows]


def get_ancestor_ids(task_id):
    """Antenati lungo ENTRAMBE le catene di una banana agganciata (parent_id nell'albero
    del committente, executor_parent_id in quello dell'esecutore): chi deve restare
    "punto di vista" (es. /ancestors) filtra poi sui soli nodi che vede."""
    rows = query_db(
        """
        WITH RECURSIVE ancestors(id, parent_id, executor_parent_id) AS (
            SELECT id, parent_id, executor_parent_id FROM tasks WHERE id = ?
            UNION
            SELECT t.id, t.parent_id, t.executor_parent_id
            FROM tasks t
            JOIN ancestors a ON t.id = a.parent_id OR t.id = a.executor_parent_id
        )
        SELECT id FROM ancestors WHERE id != ?
        """,
        [task_id, task_id],
    )
    return [r["id"] for r in rows]


def get_subtree_rows(task_id):
    """Il nodo e tutti i suoi discendenti lungo ENTRAMBI i collegamenti (parent_id ed
    executor_parent_id di una banana sistemata dall'esecutore sotto un suo nodo)."""
    return query_db(
        """
        WITH RECURSIVE subtree(id) AS (
            SELECT id FROM tasks WHERE id = ?
            UNION
            SELECT t.id FROM tasks t JOIN subtree s ON t.parent_id = s.id OR t.executor_parent_id = s.id
        )
        SELECT t.* FROM tasks t JOIN subtree s ON t.id = s.id
        """,
        [task_id],
    )


def is_open_delegation(task, outcomes):
    """Una delega interna ancora "viva": c'è un esecutore e non è chiusa-e-confermata (un
    completamento in attesa di conferma è ancora una decisione aperta). `outcomes`:
    get_delegation_outcomes(), che copre anche un task scomposto in figli dall'esecutore."""
    if task["executor_user_id"] is None:
        return False
    return outcomes[task["id"]][1] is None or bool(task["completion_pending"])


def cleanup_resolved_dependencies(task_id):
    """Una dipendenza risolta (COMPLETATO/INTERROTTO) deve sparire da sola dalla lista
    dipendenze di chi dipende da lei — sia che si tratti di `task_id` stesso sia di uno
    dei suoi antenati (un ramo può diventare risolto proprio a seguito di questa
    modifica, se `task_id` era l'ultimo discendente non risolto)."""
    ids_to_check = [task_id] + get_ancestor_ids(task_id)

    tasks = query_db(
        """
        SELECT t.id, t.parent_id, t.executor_parent_id, t.status,
               (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = t.id OR c.executor_parent_id = t.id) AS children_count
        FROM tasks t
        """
    )
    tasks_by_id = {t["id"]: t for t in tasks}
    children_by_parent = {}
    for t in tasks:
        for pid in rollup_parents(t):
            children_by_parent.setdefault(pid, []).append(t)

    cache = {}
    resolved_ids = [
        tid for tid in ids_to_check
        if resolve_dependency_status(tid, tasks_by_id, children_by_parent, cache)
        in (STATUS_COMPLETATO, STATUS_INTERROTTO)
    ]
    if resolved_ids:
        placeholders = ",".join("?" * len(resolved_ids))
        execute_db(
            f"DELETE FROM task_dependencies WHERE depends_on_id IN ({placeholders})",
            resolved_ids,
        )


def get_task(task_id):
    return query_one(
        f"""
        SELECT t.*,
               (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = t.id OR c.executor_parent_id = t.id) AS children_count,
               {EXPIRED_SQL}
        FROM tasks t
        WHERE t.id = ?
        """,
        [task_id],
    )


def rollup_parents(task):
    """I genitori "veri" di un nodo, uno per albero: parent_id (per una banana agganciata,
    la sua posizione nell'albero del committente) ed executor_parent_id (la posizione che
    l'esecutore le ha dato nel proprio). Entrambi vanno aggiornati quando cambia qualcosa
    che risale verso l'alto (rollup date, ricalcolo dopo la rimozione di un figlio)."""
    return [pid for pid in (task["parent_id"], task["executor_parent_id"]) if pid is not None]


def effective_parent_id(task, viewer_id):
    """Il genitore di `task` dal punto di vista di `viewer_id`: per l'esecutore di una banana
    agganciata che l'ha sistemata nel proprio albero è executor_parent_id, per chiunque
    altro (committente compreso) parent_id, come sempre."""
    if task["executor_parent_id"] is not None and task["executor_user_id"] == viewer_id:
        return task["executor_parent_id"]
    return task["parent_id"]


def is_anchored_delegation(task):
    """Delega interna ancorata nell'albero del committente: il suo parent_id è un nodo del
    committente. Vale per le deleghe normali e per le banane agganciate (non per le banane
    solitarie, il cui parent_id è già nell'albero dell'esecutore o NULL)."""
    if task["committente_user_id"] is None or task["parent_id"] is None:
        return False
    parent = query_one("SELECT owner_id FROM tasks WHERE id = ?", [task["parent_id"]])
    return parent is not None and parent["owner_id"] == task["committente_user_id"]


def executor_has_own_position(task):
    """La posizione nell'albero dell'esecutore sta in executor_parent_id, lasciando intatto
    parent_id? Sì per i task ancorati nell'albero del committente e per una radice con codice
    progetto delegata: con un parent_id perderebbe il codice (vedi CHECK su project_code)."""
    return (
        task["executor_parent_id"] is not None
        or (task["executor_user_id"] is not None and task["project_code"] is not None)
        or is_anchored_delegation(task)
    )


def after_child_removed(parent_id):
    """Un nodo ha appena perso un figlio (eliminato, spostato altrove, annullato): se è
    rimasto senza figli torna a essere una foglia — il suo status va ricalcolato, cosa che
    richiede prima di tutto riavere un label (un ramo non ne ha, azzerato quando aveva
    guadagnato il primo figlio) e mai un branch_closed_status "pendente" — poi il rollup
    delle date (se è tornato foglia la funzione non fa nulla: le sue date restano quelle
    dell'ultimo rollup, un punto di partenza ragionevole)."""
    if parent_id is None:
        return
    parent = get_task(parent_id)
    if parent is None:
        return
    if parent["children_count"] == 0 and parent["label"] is None:
        execute_db(
            "UPDATE tasks SET label = 'APERTO', branch_closed_status = NULL WHERE id = ?", (parent_id,)
        )
    recompute_rollup_dates(parent_id)


def notification_project_title(task, recipient_id):
    """Titolo del progetto radice a cui appartiene un task delegato, risalendo parent_id: per
    una delega nata da un nodo del committente è il progetto del committente. Una banana
    solitaria non ha un progetto del committente (il suo parent_id è la sistemazione privata
    dell'esecutore, che il committente non vede): per lui vale il titolo della banana."""
    if recipient_id == task["committente_user_id"] and not is_anchored_delegation(task):
        return task["title"]
    row = query_one(
        """
        WITH RECURSIVE up(id, parent_id, title) AS (
            SELECT id, parent_id, title FROM tasks WHERE id = ?
            UNION
            SELECT t.id, t.parent_id, t.title FROM tasks t JOIN up ON t.id = up.parent_id
        )
        SELECT title FROM up WHERE parent_id IS NULL
        """,
        [task["id"]],
    )
    return row["title"] if row else task["title"]


def notification_statements(task, recipient_id, sender_id, notification_type, old_value=None):
    """Statement per registrare una notifica nella stessa transazione dell'azione che la
    causa. `task` va passato con committente/esecutore della delega di cui si parla (prima
    di un rifiuto, dopo una delega). Titolo e progetto sono copiati: lo storico resta
    leggibile anche se il task cambia posto o viene eliminato. Mai notifiche a sé stessi."""
    if recipient_id is None or recipient_id == sender_id:
        return []
    return [(
        """
        INSERT INTO notifications (user_id, sender_id, type, task_id, task_title, project_title, old_value)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (recipient_id, sender_id, notification_type, task["id"], task["title"],
         notification_project_title(task, recipient_id), old_value),
    )]


def decision_taken_statements(task_id, notification_type):
    """Chi prende la decisione chiesta da un avviso (vedi PENDING_DECISION_SQL) non deve anche
    segnarlo come letto: lo diventa insieme alla decisione, nella stessa transazione."""
    return [(
        "UPDATE notifications SET is_read = 1 WHERE user_id = ? AND task_id = ? AND type = ?",
        (current_user_id(), task_id, notification_type),
    )]


def recent_notification(task, types):
    """L'avviso al committente sullo stesso parametro (`types`) ancora sovrascrivibile, cioè
    generato dallo stesso esecutore da non più di NOTIFICATION_OVERWRITE_SECONDS."""
    return query_one(
        f"""
        SELECT id, is_read, old_value FROM notifications
        WHERE user_id = ? AND sender_id = ? AND task_id = ? AND type IN ({",".join("?" * len(types))})
          AND created_at >= datetime('now', 'localtime', ?)
        ORDER BY id DESC LIMIT 1
        """,
        [task["committente_user_id"], task["executor_user_id"], task["id"], *types,
         f"-{NOTIFICATION_OVERWRITE_SECONDS} seconds"],
    )


def deadline_moved_statements(task, new_deadline):
    """Avviso al committente se la deadline di un task delegato viene posticipata o
    anticipata. Il mittente è sempre l'esecutore, anche quando lo spostamento risale da un
    sotto-task ridelegato a terzi. Uno spostamento entro la finestra di sovrascrittura prende
    il posto del precedente: se quello non era ancora stato letto il verso si calcola dalla
    deadline di partenza (old_value), l'ultima nota al committente, così 10 -> 20 -> 19 resta
    "posticipata" e 10 -> 20 -> 10 non lascia nulla."""
    if task["committente_user_id"] is None or not new_deadline or not task["deadline"]:
        return []
    if new_deadline == task["deadline"]:
        return []
    statements = []
    old_deadline = task["deadline"]
    previous = recent_notification(task, DEADLINE_NOTIFICATIONS)
    if previous is not None:
        statements.append(("DELETE FROM notifications WHERE id = ?", (previous["id"],)))
        if not previous["is_read"]:
            old_deadline = previous["old_value"] or old_deadline
    if new_deadline != old_deadline:
        statements.extend(notification_statements(
            task, task["committente_user_id"], task["executor_user_id"],
            "deadline_posticipata" if new_deadline > old_deadline else "deadline_anticipata",
            old_value=old_deadline,
        ))
    return statements


def get_delegation_outcomes():
    """Esito di ogni task delegato: STATUS_COMPLETATO / INTERROTTO / QUARANTENA, o None se è
    ancora aperto. Una foglia ha il proprio; un ramo (l'esecutore l'ha scomposta) quello dei
    figli, con la regola di resolve_dependency_status: tutti chiusi, COMPLETATO se almeno uno
    lo è. In più, un ramo chiuso a mano vale il suo branch_closed_status e una quarantena
    fra i figli resta distinta da "aperto", perché non deve generare notifiche.
    Un ramo il cui completamento è stato rifiutato torna aperto (None) anche se i figli sono
    ancora tutti chiusi: quello calcolato dai soli figli resta in task["children_outcome"]
    (solo sui rami)."""
    tasks = query_db(
        """
        SELECT id, title, parent_id, executor_parent_id, label, status, branch_closed_status,
               committente_user_id, executor_user_id, completion_pending, completion_decision
        FROM tasks
        """
    )
    children_by_parent = {}
    for t in tasks:
        for pid in rollup_parents(t):
            children_by_parent.setdefault(pid, []).append(t)

    def outcome(task):
        children = children_by_parent.get(task["id"])
        if not children:
            return task["status"] if task["label"] == "CHIUSO" else None
        result = task["branch_closed_status"]
        if result is None:
            outcomes = {outcome(c) for c in children}
            result = next(
                (r for r in (None, STATUS_QUARANTENA, STATUS_COMPLETATO) if r in outcomes), STATUS_INTERROTTO
            )
        task["children_outcome"] = result
        if result == STATUS_COMPLETATO and task["completion_decision"] == "rifiutato":
            return None
        return result

    return {t["id"]: (t, outcome(t)) for t in tasks if t["executor_user_id"] is not None}


def branch_completion_statements(outcomes):
    """Tiene allineata la conferma del completamento sui task delegati scomposti in figli,
    che non vengono mai chiusi a mano: appena i figli li completano aspettano la decisione
    del committente (completion_pending, come una foglia chiusa COMPLETATO); se non sono più
    completi l'attesa e la decisione precedente decadono, così il prossimo completamento
    andrà confermato di nuovo."""
    statements = []
    for task_id, (task, outcome) in outcomes.items():
        if task.get("children_outcome", outcome) != STATUS_COMPLETATO:
            if task["completion_pending"] or task["completion_decision"]:
                statements.append((
                    "UPDATE tasks SET completion_pending = 0, completion_decision = NULL WHERE id = ?", (task_id,)
                ))
        elif "children_outcome" in task and not task["completion_pending"] and not task["completion_decision"]:
            statements.append(("UPDATE tasks SET completion_pending = 1 WHERE id = ?", (task_id,)))
    return statements


def notifies_outcome_changes(view):
    """Decoratore per le route che possono cambiare l'esito di un task delegato, direttamente
    o attraverso i suoi discendenti (chiudere l'ultimo figlio aperto completa il ramo,
    aggiungerne uno lo riapre): confronta gli esiti prima e dopo, avvisa i committenti e
    aggiorna l'attesa di conferma dei rami."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        before = get_delegation_outcomes()
        response = view(*args, **kwargs)
        after = get_delegation_outcomes()
        statements = branch_completion_statements(after)
        for task_id, (task, new) in after.items():
            old_task, old = before.get(task_id, (None, None))
            if old_task is None or old == new or task["executor_user_id"] != old_task["executor_user_id"]:
                continue
            if new == STATUS_COMPLETATO:
                notification_type = "attivita_completata"
            elif new == STATUS_INTERROTTO:
                notification_type = "attivita_interrotta"
            elif new is None and old != STATUS_QUARANTENA:
                notification_type = "attivita_riaperta"
            else:
                continue  # da/verso la quarantena: nessun avviso
            # chi ha rifiutato il completamento sa già di averlo riaperto
            if task["committente_user_id"] == current_user_id():
                continue
            previous = recent_notification(task, STATE_NOTIFICATIONS)
            if previous is not None:
                statements.append(("DELETE FROM notifications WHERE id = ?", (previous["id"],)))
            statements.extend(notification_statements(
                task, task["committente_user_id"], task["executor_user_id"], notification_type
            ))
        if statements:
            execute_transaction(statements)
        return response
    return wrapper


def recompute_rollup_dates(node_id):
    """Le date di un nodo con figli non si impostano più a mano: sono sempre il rollup
    automatico dei figli (la minima data di esecuzione, la massima deadline). Va richiamata
    ogni volta che cambia la composizione dei figli di `node_id` o la data di uno di essi;
    se il valore risultante cambia davvero, si propaga ricorsivamente anche al genitore di
    `node_id` (e così via fino alla radice), così una modifica su una foglia profonda
    rimane sempre coerente con tutti i suoi antenati senza doverli toccare a mano."""
    node = get_task(node_id)
    if node is None or node["children_count"] == 0:
        return

    children = query_db(
        "SELECT execution_date, deadline FROM tasks WHERE parent_id = ? OR executor_parent_id = ?",
        [node_id, node_id],
    )
    exec_dates = [c["execution_date"] for c in children if c["execution_date"]]
    deadlines = [c["deadline"] for c in children if c["deadline"]]
    new_execution_date = min(exec_dates) if exec_dates else None
    new_deadline = max(deadlines) if deadlines else None

    if new_execution_date == node["execution_date"] and new_deadline == node["deadline"]:
        return  # nessun cambiamento: niente da propagare più in alto

    fields = {"execution_date": new_execution_date, "deadline": new_deadline}
    # se questo nodo è la cima di una delega, uno spostamento della deadline dovuto al rollup dei
    # figli dell'esecutore deve avvisare il committente esattamente come un cambio diretto
    # (vedi update_task): una volta che il nodo delegato diventa un ramo, la sua deadline
    # cambia sempre e solo per questa via
    set_clause = ", ".join(f"{key} = ?" for key in fields)
    execute_transaction([
        (f"UPDATE tasks SET {set_clause} WHERE id = ?", (*fields.values(), node_id)),
        *deadline_moved_statements(node, new_deadline),
    ])
    for pid in rollup_parents(node):
        recompute_rollup_dates(pid)


def recompute_subtree_rollup(node_id):
    """'Auto-guarigione' del rollup su tutto un sottoalbero: a differenza di
    recompute_rollup_dates (che aggiorna un nodo dai suoi figli e propaga verso l'alto),
    questa scende PRIMA in tutti i rami discendenti (dal basso verso l'alto, figli prima
    dei genitori) così ognuno usa già i valori aggiornati dei propri figli. Serve a
    correggere derive che l'aggiornamento incrementale potrebbe in teoria non aver
    coperto (es. dati storici precedenti all'introduzione del rollup automatico) — viene
    richiamata quando si apre la vista Gantt o la configurazione di un ramo, non a ogni
    modifica (per quello basta e avanza recompute_rollup_dates)."""
    node = get_task(node_id)
    if node is None or node["children_count"] == 0:
        return
    for child in query_db("SELECT id FROM tasks WHERE parent_id = ? OR executor_parent_id = ?", [node_id, node_id]):
        recompute_subtree_rollup(child["id"])
    recompute_rollup_dates(node_id)


@app.route("/tasks/<int:task_id>/recompute-rollup", methods=["POST"])
def recompute_rollup(task_id):
    if require_owned_task(task_id) is None:
        return {"error": "Task non trovato"}, 404
    recompute_subtree_rollup(task_id)
    return {"status": "ok"}


# preambolo condiviso da get_carico_leaves e get_leaves_carico: tutti i task visibili
# all'utente corrente (come owner o come committente) con lo status "live" ricalcolato
# (dipendenze comprese) esattamente come in GET /tasks — la colonna status in tabella può
# essere superata da un cambiamento altrove nel grafo delle dipendenze, mai aggiornata da
# una semplice lettura, quindi va sempre ricalcolata qui, non letta as-is dal db
def _owned_tasks_status_context():
    tasks = query_db(
        "SELECT t.*, (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = t.id OR c.executor_parent_id = t.id) AS children_count "
        "FROM tasks t WHERE t.owner_id = ? OR t.committente_user_id = ?",
        [current_user_id(), current_user_id()],
    )
    tasks_by_id = {t["id"]: t for t in tasks}
    children_by_parent = {}
    for t in tasks:
        pid = effective_parent_id(t, current_user_id())
        if pid is not None:
            children_by_parent.setdefault(pid, []).append(t)

    deps_by_task = {}
    for r in query_db("SELECT task_id, depends_on_id FROM task_dependencies"):
        if r["task_id"] in tasks_by_id:
            deps_by_task.setdefault(r["task_id"], []).append(r["depends_on_id"])

    resolution_cache = {}
    today = date.today().isoformat()
    for t in tasks:
        if t["label"] == "APERTO":
            dep_statuses = [
                # una dipendenza fuori dai task visibili (task del committente da cui dipende
                # una foglia delegata) conta come non risolta: quelle risolte vengono già
                # cancellate da cleanup_resolved_dependencies
                resolve_dependency_status(d, tasks_by_id, children_by_parent, resolution_cache)
                if d in tasks_by_id else None
                for d in deps_by_task.get(t["id"], [])
            ]
            t["status"] = compute_open_status(
                t["execution_date"], t["deadline"], t["assegnato"], dep_statuses, today,
                is_delegated_internally=t["executor_user_id"] is not None,
            )

    return tasks_by_id, children_by_parent


# usata dal grafico "carico complessivo" in cima alla Vista Gantt (render_gantt.js): riusa
# collect_active_leaves (stessa funzione della Vista Carico di lavoro) invece di duplicare
# in JS la formula del carico — già corretta due volte in questa sessione, va tenuta in un
# solo posto. Owner-gated come "Vista Gantt" stessa (mai proposta al committente).
@app.route("/tasks/<int:task_id>/carico-leaves", methods=["GET"])
def get_carico_leaves(task_id):
    if require_owned_task(task_id) is None:
        return {"error": "Task non trovato"}, 404
    tasks_by_id, children_by_parent = _owned_tasks_status_context()
    return jsonify(collect_active_leaves(task_id, tasks_by_id, children_by_parent))


# usata dal grafico del carico di lavoro sopra la vista Calendario in Vista Foglie
# (render_leaves.js/render_calendar.js): a differenza di get_carico_leaves non cammina un
# sottoalbero, riceve direttamente l'elenco (già appiattito e filtrato lato client secondo
# i filtri di Vista Foglie selezionati) delle foglie attualmente visualizzate, e ne calcola
# il carico con la stessa formula (_leaf_is_schedulable/_leaf_plateau_value), mai duplicata
# in JS. Conta solo le foglie di cui l'utente corrente è owner — dopo una delega è
# l'esecutore (il vero owner_id aggiornato), mai il solo committente: stessa esclusione che
# collect_active_leaves applica scendendo da un progetto (mai contare due volte, sotto il
# progetto originale E sotto la propria vista, lo stesso carico delegato altrove)
@app.route("/leaves-carico", methods=["POST"])
def get_leaves_carico():
    data = request.get_json() or {}
    try:
        ids = [int(x) for x in (data.get("ids") or [])]
    except (TypeError, ValueError):
        return {"error": "ids non valido"}, 400
    if not ids:
        return jsonify([])

    tasks_by_id, _ = _owned_tasks_status_context()
    result = [
        {
            "execution_date": t["execution_date"],
            "deadline": t["deadline"],
            "value": _leaf_plateau_value(t),
        }
        for leaf_id in ids
        if (t := tasks_by_id.get(leaf_id)) is not None
        and t["owner_id"] == current_user_id()
        and _leaf_is_schedulable(t)
    ]
    return jsonify(result)


# ---------------------------------------------------------------------------
# Tasks API
# ---------------------------------------------------------------------------

@app.route("/tasks", methods=["GET"])
def get_tasks():
    # ?all=1, solo per un superuser: vista di supervisione su tutto il db (tutti i progetti
    # di tutti gli utenti), non solo i propri task come owner/committente. Il resto della
    # funzione non cambia: la logica di "punto di vista" più sotto (confronti con
    # current_user_id()) semplicemente non scatta per i task altrui, quindi il superuser vede
    # lo status interno reale di ogni nodo invece della versione filtrata per il committente
    see_all = request.args.get("all") == "1" and current_user_is_superuser()

    if see_all:
        tasks = query_db(
            f"""
            SELECT t.*,
                   (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = t.id OR c.executor_parent_id = t.id) AS children_count,
                   {EXPIRED_SQL},
                   {DEADLINE_APPROACHING_SQL}
            FROM tasks t
            ORDER BY t.id
            """
        )
    else:
        tasks = query_db(
            f"""
            SELECT t.*,
                   (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = t.id OR c.executor_parent_id = t.id) AS children_count,
                   {EXPIRED_SQL},
                   {DEADLINE_APPROACHING_SQL}
            FROM tasks t
            WHERE t.owner_id = ? OR t.committente_user_id = ?
            ORDER BY t.id
            """,
            [current_user_id(), current_user_id()],
        )

    users_by_id = {u["id"]: u["username"] for u in query_db("SELECT id, username FROM users")}
    for t in tasks:
        t["owner_username"] = users_by_id.get(t["owner_id"])
        t["committente_username"] = users_by_id.get(t["committente_user_id"])
        t["executor_username"] = users_by_id.get(t["executor_user_id"])
        t["cancel_notice_username"] = users_by_id.get(t["cancel_notice_from"])

    # banana agganciata: due posizioni, una per albero (vedi effective_parent_id). Ogni
    # viewer riceve in parent_id quella del PROPRIO albero, così tutto il resto (qui sotto e
    # nel frontend) costruisce l'albero come sempre; executor_parent_id (un nodo
    # dell'esecutore) non viene mai mostrato al committente. La vista di supervisione del
    # superuser (?all=1) resta sulla struttura reale (parent_id = albero del committente).
    # can_place: l'esecutore può trascinare il nodo nel proprio albero (banane solitarie, e
    # banane agganciate già accettate) — mirror di require_movable_task/move_task
    me = current_user_id()
    # effective_project_code: il codice del progetto a cui il nodo appartiene, per chi guarda.
    # carried_project_code: solo sulle banane ricevute, il codice che si portano dietro e che
    # limita gli alberi in cui l'esecutore può sistemarle (vedi move_task)
    codes = ProjectCodes()
    for t in tasks:
        t["effective_project_code"] = codes.for_viewer(t, me)
        t["carried_project_code"] = None
        t["can_place"] = False
        if t["executor_user_id"] == me and t["ticket_owner_id"] is not None:
            anchored = is_anchored_delegation(t)
            own_position = executor_has_own_position(t)
            t["can_place"] = not own_position or t["delegation_status"] == DELEGATION_ACCETTATA
            if own_position:
                t["carried_project_code"] = codes.origin(t["id"])
            t["anchored_banana"] = anchored
        else:
            t["anchored_banana"] = t["ticket_owner_id"] is not None and is_anchored_delegation(t)
        if see_all:
            continue
        if t["executor_user_id"] == me and t["executor_parent_id"] is not None:
            t["parent_id"] = t["executor_parent_id"]
        elif t["executor_user_id"] != me:
            t["executor_parent_id"] = None

    task_ids = {t["id"] for t in tasks}
    deps_by_task = {}
    for r in query_db("SELECT task_id, depends_on_id FROM task_dependencies"):
        if r["task_id"] in task_ids:
            deps_by_task.setdefault(r["task_id"], []).append(r["depends_on_id"])

    tasks_by_id = {t["id"]: t for t in tasks}
    children_by_parent = {}
    for t in tasks:
        # parent_id è già quello del punto di vista del viewer (vedi sopra); solo nella vista
        # di supervisione una banana agganciata è figlia di entrambi i suoi genitori
        for pid in (rollup_parents(t) if see_all else [t["parent_id"]]):
            if pid is not None:
                children_by_parent.setdefault(pid, []).append(t)
    # un task delegato e poi scomposto dall'esecutore: il committente non ne vede i figli,
    # quindi l'esito (completato, interrotto...) va calcolato sul database intero
    delegated_branches = [
        t["id"] for t in tasks if t["committente_user_id"] == current_user_id() and t["children_count"] > 0
    ]
    delegation_outcomes = get_delegation_outcomes() if delegated_branches else {}
    resolution_cache = {tid: delegation_outcomes[tid][1] for tid in delegated_branches}
    today = date.today().isoformat()

    # un ramo "chiuso" (branch_closed_status) nasconde tutto il suo sottoalbero dalla vista
    # Foglie, senza toccare lo stato dei figli (restano APERTO, invariati) — reversibile
    # riaprendo il ramo. Propagazione dall'alto verso il basso, opposta a quelle già presenti
    # più sotto (delegation_pending_descendant ecc., che risalgono da una foglia agli antenati)
    for t in tasks:
        t["hidden_in_foglie"] = False
    for t in tasks:
        if t["branch_closed_status"] is None:
            continue
        stack = list(children_by_parent.get(t["id"], []))
        while stack:
            child = stack.pop()
            child["hidden_in_foglie"] = True
            stack.extend(children_by_parent.get(child["id"], []))

    # dipendenze verso task che il viewer non vede (tipicamente: la foglia delegata dipende
    # da un task del committente). Restano dipendenze vere (lo stato ne tiene conto, vedi
    # sotto); al viewer servono almeno titolo, deadline e responsabile per mostrarle
    hidden_dep_ids = {d for ids in deps_by_task.values() for d in ids if d not in tasks_by_id}
    hidden_deps = {}
    if hidden_dep_ids:
        for r in query_db(
            f"""
            SELECT t.id, t.title, t.deadline, u.username AS owner_username
            FROM tasks t JOIN users u ON u.id = t.owner_id
            WHERE t.id IN ({','.join('?' * len(hidden_dep_ids))})
            """,
            list(hidden_dep_ids),
        ):
            hidden_deps[r["id"]] = dict(r)

    for t in tasks:
        t["dependency_ids"] = deps_by_task.get(t["id"], [])
        t["external_dependencies"] = [hidden_deps[d] for d in t["dependency_ids"] if d in hidden_deps]
        t["execution_passed"] = False
        if t["label"] == "APERTO":
            t["execution_passed"] = bool(t["execution_date"] and t["execution_date"] < today)
            dep_statuses = [
                resolve_dependency_status(d, tasks_by_id, children_by_parent, resolution_cache)
                if d in tasks_by_id else None  # non visibile: non risolta, vedi external_dependencies
                for d in t["dependency_ids"]
            ]
            t["status"] = compute_open_status(
                t["execution_date"], t["deadline"], t["assegnato"], dep_statuses, today,
                is_delegated_internally=t["executor_user_id"] is not None,
            )

            # il committente non deve vedere la progressione interna dell'esecutore (Pianificato/
            # Dipendente/Bloccato/Attivo sono "affari" dell'esecutore): per lui un task delegato
            # internamente resta un generico DELEGATO finché non scade la deadline, esattamente
            # come già accade per la delega esterna — stessa etichetta/colore, stesso significato
            if t["committente_user_id"] == current_user_id() and t["status"] != STATUS_IN_RITARDO:
                t["status"] = STATUS_DELEGATO

    # se l'esecutore trasforma il nodo delegato in un ramo (aggiungendogli figli), per il
    # committente resta comunque concettualmente "quella foglia delegata": lui non vede mai i
    # figli reali (di un altro owner), quindi deve continuare a vederlo come un task lavorabile
    # con uno status, non come un ramo "vuoto" senza status che sparirebbe anche da Vista
    # Foglie. Le date restano quelle già in colonna (rollup salvato, aggiornato dall'esecutore
    # a ogni modifica dei suoi figli — vedi recompute_rollup_dates), quindi il confronto con
    # la deadline resta valido anche qui
    for t in tasks:
        if t["committente_user_id"] == current_user_id() and t["executor_user_id"] is not None and t["children_count"] > 0:
            t["status"] = (
                delegation_outcomes[t["id"]][1]
                or (STATUS_IN_RITARDO if (t["deadline"] and today >= t["deadline"]) else STATUS_DELEGATO)
            )

    # tempo stimato di un ramo: mai memorizzato (la colonna resta NULL, azzerata nello
    # stesso istante in cui una foglia guadagna il primo figlio), sempre ricalcolato qui
    # come somma delle foglie discendenti attive — sovrascrive solo per i rami, il valore
    # di una foglia è già quello vero letto dal db (SELECT t.* più sopra)
    estimated_cache = {}
    # per un ramo delegato (children_by_parent, limitato a ciò che QUESTO viewer vede, non
    # conterrebbe i figli reali se il viewer è il committente e l'esecutore li ha creati),
    # pre-carica in cache il valore vero calcolato interrogando il database reale: la
    # ricorsione sotto lo trova già pronto (prima riga della funzione: "if node_id in
    # cache") e lo somma correttamente anche negli antenati, invece di propagare "—" verso
    # l'alto solo perché il committente non vede quel sottoalbero
    for t in tasks:
        if t["children_count"] > 0 and t["committente_user_id"] == current_user_id():
            estimated_cache[t["id"]] = compute_estimated_days_rollup_unscoped(t["id"])
    for t in tasks:
        if t["children_count"] > 0:
            t["estimated_days"] = compute_estimated_days_rollup(t["id"], tasks_by_id, children_by_parent, estimated_cache)

    # carico di lavoro odierno (%) di ogni nodo (mostrato nella finestra di configurazione):
    # stessa idea del rollup del tempo stimato appena sopra — un ramo delegato internamente
    # visibile al committente può avere figli reali (di un altro owner) assenti da
    # children_by_parent per lui, quindi si pre-carica in cache il valore vero
    carico_cache = {}
    today_date = date.today()
    for t in tasks:
        if t["children_count"] > 0 and t["committente_user_id"] == current_user_id():
            carico_cache[t["id"]] = compute_carico_lavoro_rollup_unscoped(t["id"], today_date)
    for t in tasks:
        t["carico_lavoro"] = compute_carico_lavoro_rollup(t["id"], tasks_by_id, children_by_parent, carico_cache, today_date)

    # propaga "expired" verso l'alto (padre, nonno, ... fino alla radice): un ramo non è mai
    # "expired" di suo (la sua deadline è il rollup MAX dei figli, quindi in genere non ancora
    # raggiunta anche quando un figlio più urgente lo è già), ma deve comunque segnalare la
    # presenza di una foglia scaduta al suo interno senza dover essere espanso.
    # Un nodo delegato diventato ramo non ha mai `expired` true (EXPIRED_SQL richiede
    # label='APERTO', che un ramo non ha più) anche quando per il committente il suo status è
    # IN_RITARDO: senza includerlo esplicitamente qui, quel ritardo non risalirebbe mai verso
    # gli antenati con l'albero collassato.
    for t in tasks:
        t["expired_descendant"] = False
    for t in tasks:
        is_delegated_branch_late = (
            t["committente_user_id"] == current_user_id()
            and t["executor_user_id"] is not None
            and t["children_count"] > 0
            and t["status"] == STATUS_IN_RITARDO
        )
        if not t["expired"] and not is_delegated_branch_late:
            continue
        pid = t["parent_id"]
        while pid is not None:
            parent = tasks_by_id.get(pid)
            if parent is None or parent["expired_descendant"]:
                break
            parent["expired_descendant"] = True
            pid = parent["parent_id"]

    # stessa propagazione verso l'alto per le due fasi di attesa-decisione (delega da
    # accettare, completamento da confermare): non serve filtrare per
    # committente_user_id, perché tasks_by_id è già la sola porzione di albero visibile al
    # viewer corrente (owner o committente) — la stessa logica copre
    # quindi "sia lato committente che lato esecutore" senza bisogno di due varianti. Lato
    # esecutore in pratica non risale mai: il nodo delegato non ha un genitore visibile nel
    # suo result set (resta un "figlio orfano" trattato come radice), quindi il while sotto
    # trova subito parent is None e non propaga nulla, correttamente
    for t in tasks:
        t["delegation_pending_descendant"] = False
        t["completion_pending_descendant"] = False
    for t in tasks:
        if t["delegation_status"] != DELEGATION_IN_ATTESA:
            continue
        pid = t["parent_id"]
        while pid is not None:
            parent = tasks_by_id.get(pid)
            if parent is None or parent["delegation_pending_descendant"]:
                break
            parent["delegation_pending_descendant"] = True
            pid = parent["parent_id"]
    for t in tasks:
        if not t["completion_pending"]:
            continue
        pid = t["parent_id"]
        while pid is not None:
            parent = tasks_by_id.get(pid)
            if parent is None or parent["completion_pending_descendant"]:
                break
            parent["completion_pending_descendant"] = True
            pid = parent["parent_id"]

    return jsonify(tasks)


@app.route("/tasks", methods=["POST"])
@notifies_outcome_changes
def create_task():
    data = request.get_json() or {}

    try:
        title = validate_title(data.get("title"))
        description = validate_description(data.get("description"))
        deadline = validate_date(data.get("deadline"), "deadline")
        execution_date = validate_date(data.get("execution_date"), "execution_date")
        assegnato = validate_assegnato(data.get("assegnato"))
        label = validate_label(data.get("label")) or "APERTO"
        status = validate_status(data.get("status"))
        estimated_days = validate_estimated_days(data.get("estimated_days"))
        project_code = validate_project_code(data.get("project_code"))
        dependency_ids = [int(x) for x in data.get("dependency_ids") or []]

        fields = {}
        if label == "APERTO":
            execution_date = enforce_open_task_rules(fields, execution_date, deadline, assegnato, dependency_ids)
            status = None
        else:
            if status not in CLOSED_STATUSES:
                raise ValueError("Un task chiuso richiede status QUARANTENA, COMPLETATO o INTERROTTO")
            dependency_ids = []

        validate_dependencies(None, dependency_ids)
    except ValueError as e:
        return {"error": str(e)}, 400

    parent_id = data.get("parent_id")
    parent = None
    if parent_id is not None:
        parent = require_owned_task(parent_id)
        if parent is None:
            return {"error": "Nodo padre non trovato"}, 404
        if parent["children_count"] == 0 and parent["label"] == "CHIUSO":
            return {"error": "Non è possibile creare sotto-attività da questa foglia (chiusa)"}, 409

    if project_code is not None:
        if parent_id is not None:
            return {"error": "Il codice progetto è impostabile solo su un progetto radice"}, 409
        if not current_user_can_set_project_code():
            return {"error": "Non sei autorizzato a impostare il codice progetto"}, 403
        existing_owner = find_project_code_owner_username(project_code)
        if existing_owner is not None:
            return {"error": f"Codice progetto già utilizzato da {existing_owner}."}, 409

    # primo figlio di una foglia senza date proprie: eredita quelle del padre, che altrimenti
    # le perderebbe col rollup. Un null esplicito (campi svuotati nel form) vale come scelta,
    # tranne sotto un task delegato, che non può restare senza date
    if (
        parent is not None and parent["children_count"] == 0
        and execution_date is None and deadline is None
        and (parent["executor_user_id"] is not None or not {"execution_date", "deadline"} & data.keys())
    ):
        execution_date, deadline = parent["execution_date"], parent["deadline"]

    # canale "ticket" (vedi ticket_owner_id in init_db.py), da delegare subito a un collega:
    # senza parent_id è una banana "solitaria" (nessuna casa nell'albero del creatore), con
    # parent_id è una banana "agganciata" a un nodo del creatore (oggi dall'interfaccia si
    # ottiene soprattutto con "Delega come banana" su una foglia esistente, vedi delegate_task),
    # che lì resta visibile anche dopo che l'esecutore l'ha sistemata nel proprio albero
    is_ticket = bool(data.get("is_ticket"))
    ticket_owner_id = current_user_id() if is_ticket else None

    new_id = execute_db(
        """
        INSERT INTO tasks (parent_id, owner_id, title, description, deadline, execution_date,
                            assegnato, label, status, estimated_days, project_code, ticket_owner_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (parent_id, current_user_id(), title, description, deadline, execution_date, assegnato, label, status,
         estimated_days, project_code, ticket_owner_id),
    )

    statements = []
    # una foglia che diventa nodo padre perde status/focus/label e le sue dipendenze
    if parent is not None and parent["children_count"] == 0:
        statements.append((
            "UPDATE tasks SET status = NULL, focus = 0, label = NULL, assegnato = NULL, estimated_days = NULL WHERE id = ?",
            (parent_id,),
        ))
        statements.append((
            "DELETE FROM task_dependencies WHERE task_id = ? OR depends_on_id = ?",
            (parent_id, parent_id),
        ))
    if dependency_ids:
        statements.extend(replace_dependencies_statements(new_id, dependency_ids))

    if statements:
        execute_transaction(statements)

    # il nuovo figlio partecipa subito al rollup automatico delle date del padre
    # (sia che il padre fosse già un ramo, sia che l'abbia appena diventato)
    if parent_id is not None:
        recompute_rollup_dates(parent_id)

    return {"id": new_id}, 201


@app.route("/tasks/<int:task_id>", methods=["PUT"])
@notifies_outcome_changes
def update_task(task_id):
    task = require_owned_task(task_id)
    if task is None:
        return {"error": "Task non trovato"}, 404

    data = request.get_json() or {}
    fields = {}

    try:
        if "title" in data:
            fields["title"] = validate_title(data["title"])
        if "description" in data:
            fields["description"] = validate_description(data["description"])
        if "deadline" in data:
            fields["deadline"] = validate_date(data["deadline"], "deadline")
        if "execution_date" in data:
            fields["execution_date"] = validate_date(data["execution_date"], "execution_date")
        if "assegnato" in data:
            fields["assegnato"] = validate_assegnato(data["assegnato"])
        if "label" in data:
            fields["label"] = validate_label(data["label"])
        if "status" in data:
            fields["status"] = validate_status(data["status"])
        if "estimated_days" in data:
            fields["estimated_days"] = validate_estimated_days(data["estimated_days"])
        if "project_code" in data:
            fields["project_code"] = validate_project_code(data["project_code"])
        if "branch_closed_status" in data:
            fields["branch_closed_status"] = validate_status(data["branch_closed_status"])
    except ValueError as e:
        return {"error": str(e)}, 400

    dependency_ids = data.get("dependency_ids")
    if dependency_ids is not None:
        dependency_ids = [int(x) for x in dependency_ids]

    if not fields and dependency_ids is None:
        return {"error": "Nessun campo da aggiornare"}, 400

    # un task delegato completato E già confermato dal committente (completion_pending
    # tornato a 0 dopo /confirm-completion, non semplicemente mai stato delegato) non è più
    # modificabile nemmeno dall'esecutore: resta libero solo lo stato aperto/chiuso, per
    # poterlo comunque riaprire se davvero necessario. I campi possono essere reinviati
    # invariati (il modale rimanda sempre l'intero form): si blocca solo un cambio vero
    locked_complete = task["completion_decision"] == "confermato" or (
        task["executor_user_id"] is not None
        and task["label"] == "CHIUSO"
        and task["status"] == STATUS_COMPLETATO
        and not task["completion_pending"]
    )
    if locked_complete:
        changed_other_fields = any(
            key not in ("label", "status", "branch_closed_status") and fields[key] != task[key] for key in fields
        )
        changed_dependencies = dependency_ids is not None and set(dependency_ids) != set(get_dependency_ids(task_id))
        if changed_other_fields or changed_dependencies:
            return {
                "error": "Un task completato e con completamento confermato non è più modificabile: resta libero solo lo stato aperto/chiuso"
            }, 409

    label = fields.get("label", task["label"])
    if (fields.get("label") is not None or fields.get("status") is not None) and task["children_count"] > 0:
        return {"error": "Un nodo con figli non può avere status/label"}, 409

    # simmetrico al controllo sopra: branch_closed_status esiste solo per un ramo (mai una
    # foglia, che chiude sé stessa col campo Status normale) — un flag di sola visibilità in
    # Foglie, indipendente da label/status che restano sempre NULL su un ramo
    if "branch_closed_status" in fields:
        if task["children_count"] == 0:
            return {"error": "Solo un nodo con figli può avere questo campo"}, 409
        if fields["branch_closed_status"] is not None and fields["branch_closed_status"] not in BRANCH_CLOSED_STATUSES:
            return {"error": "Un ramo chiuso richiede status QUARANTENA o INTERROTTO"}, 400

    if "project_code" in fields:
        if task["parent_id"] is not None:
            return {"error": "Il codice progetto è impostabile solo su un progetto radice"}, 409
        if not current_user_can_set_project_code():
            return {"error": "Non sei autorizzato a impostare il codice progetto"}, 403
        if task["committente_user_id"] is not None and fields["project_code"] != task["project_code"]:
            return {"error": "Il codice progetto di un task delegato lo decide solo il committente"}, 403
        if fields["project_code"] is not None:
            # solo se il codice cambia: il modale lo rimanda a ogni salvataggio
            changed = fields["project_code"] != task["project_code"]
            conflicts = conflicting_received_codes(get_subtree_rows(task_id), fields["project_code"]) if changed else []
            if conflicts:
                banana, code = conflicts[0]
                return {"error": f"Il progetto contiene la banana «{banana['title']}» del progetto {code}: spostala prima di assegnare un altro codice"}, 409
            existing_owner = find_project_code_owner_username(fields["project_code"], exclude_task_id=task_id)
            if existing_owner is not None:
                return {"error": f"Codice progetto già utilizzato da {existing_owner}."}, 409

    execution_date = fields.get("execution_date", task["execution_date"])
    deadline = fields.get("deadline", task["deadline"])
    assegnato = fields.get("assegnato", task["assegnato"])
    final_dependency_ids = dependency_ids if dependency_ids is not None else get_dependency_ids(task_id)

    try:
        if task["children_count"] > 0:
            # un nodo con figli non ha label/status (non è né APERTO né CHIUSO) e le sue
            # date/tempo stimato non si impostano più a mano: sono sempre calcolati
            # automaticamente dai figli
            if "execution_date" in fields or "deadline" in fields or "estimated_days" in fields:
                return {
                    "error": "Le date e il tempo stimato di un nodo con figli sono calcolati automaticamente dai figli"
                }, 409
            enforce_open_task_rules(fields, execution_date, deadline, assegnato, final_dependency_ids)
        elif label == "APERTO":
            if "status" in fields:
                return {"error": "Lo status di un task APERTO è calcolato automaticamente"}, 409
            # una volta delegato internamente, l'esecutore può spostare le date ma non
            # azzerarle: altrimenti lo status tornerebbe IN LISTA, che per un task delegato
            # non ha senso (il committente lo vedrebbe come "delegato" senza che lo sia più)
            if task["executor_user_id"] is not None and (execution_date is None or deadline is None):
                return {
                    "error": "Un task delegato internamente non può restare senza data di esecuzione o deadline"
                }, 409
            execution_date = enforce_open_task_rules(fields, execution_date, deadline, assegnato, final_dependency_ids)
            fields["status"] = None
            fields["completion_pending"] = 0
        else:
            final_status = fields.get("status", task["status"])
            if final_status not in CLOSED_STATUSES:
                return {"error": "Un task chiuso richiede status QUARANTENA, COMPLETATO o INTERROTTO"}, 400
            fields["status"] = final_status
            if dependency_ids:
                return {"error": "Un task chiuso non può avere dipendenze"}, 409
            final_dependency_ids = []
            # l'esecutore che chiude una propria foglia delegata come COMPLETATO non la
            # chiude davvero: apre la fase di accettazione del completamento (analoga a
            # quella della delega), il committente deve confermare o rifiutare — vedi
            # /confirm-completion e /reject-completion. QUARANTENA/INTERROTTO restano
            # chiusure istantanee come oggi, così come qualunque chiusura non delegata
            fields["completion_pending"] = 1 if (
                task["executor_user_id"] is not None and final_status == STATUS_COMPLETATO
            ) else 0

        if dependency_ids is not None:
            validate_dependencies(task_id, dependency_ids)
    except ValueError as e:
        return {"error": str(e)}, 400

    new_ex = fields.get("execution_date", task["execution_date"])
    new_dl = fields.get("deadline", task["deadline"])
    statements = []
    if fields:
        set_clause = ", ".join(f"{key} = ?" for key in fields)
        statements.append((f"UPDATE tasks SET {set_clause} WHERE id = ?", (*fields.values(), task_id)))
    if dependency_ids is not None:
        statements.extend(replace_dependencies_statements(task_id, dependency_ids))

    # avviso al committente di un task delegato (quelli di stato: notifies_outcome_changes)
    statements.extend(deadline_moved_statements(task, new_dl))

    execute_transaction(statements)

    # se le date di una foglia sono appena cambiate, il rollup automatico del padre (e dei
    # suoi antenati) va ricalcolato di conseguenza
    if task["children_count"] == 0 and (new_ex != task["execution_date"] or new_dl != task["deadline"]):
        for pid in rollup_parents(task):
            recompute_rollup_dates(pid)

    # una dipendenza appena risolta (o un ramo diventato risolto grazie a questa modifica)
    # deve sparire da sola dalle dipendenze di chi la usa
    cleanup_resolved_dependencies(task_id)

    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/focus", methods=["PATCH"])
def set_focus(task_id):
    task = require_owned_task(task_id)
    if task is None:
        return {"error": "Task non trovato"}, 404

    data = request.get_json() or {}
    focus = bool(data.get("focus"))

    if focus:
        if task["children_count"] > 0:
            return {"error": "Solo le foglie possono avere il focus"}, 409
        if task["label"] == "CHIUSO":
            return {"error": "Un task chiuso non può avere il focus"}, 409
        execute_transaction([
            ("UPDATE tasks SET focus = 0 WHERE focus = 1 AND owner_id = ?", (current_user_id(),)),
            ("UPDATE tasks SET focus = 1 WHERE id = ?", (task_id,)),
        ])
    else:
        execute_db("UPDATE tasks SET focus = 0 WHERE id = ?", (task_id,))

    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/parent", methods=["PATCH"])
@notifies_outcome_changes
def move_task(task_id):
    task = require_movable_task(task_id)
    if task is None:
        return {"error": "Task non trovato"}, 404

    data = request.get_json() or {}
    new_parent_id = data.get("parent_id")

    # l'esecutore di una banana agganciata la sistema nel PROPRIO albero: cambia solo
    # executor_parent_id, la posizione nell'albero del committente (parent_id) resta dov'è
    executor_placement = (
        task["executor_user_id"] == current_user_id()
        and task["ticket_owner_id"] is not None
        and executor_has_own_position(task)
    )
    if executor_placement and task["delegation_status"] != DELEGATION_ACCETTATA:
        return {"error": "Accetta la banana prima di sistemarla nel tuo albero"}, 409
    parent_column = "executor_parent_id" if executor_placement else "parent_id"

    new_parent = None
    if new_parent_id is not None:
        # un superuser può scegliere come nuovo genitore anche un nodo che non possiede
        # (serve proprio a poter fondere due progetti paralleli di due utenti diversi),
        # require_owned_task resta la regola per chiunque altro
        new_parent = get_task(new_parent_id) if current_user_is_superuser() else require_owned_task(new_parent_id)
        if new_parent is None:
            return {"error": "Nodo padre non trovato"}, 404
        if new_parent["children_count"] == 0 and new_parent["label"] == "CHIUSO":
            return {"error": "Non è possibile spostare un nodo sotto questa foglia (chiusa)"}, 409

        # il nuovo padre non può essere il nodo stesso né un suo discendente (ciclo)
        subtree = get_subtree_rows(task_id)
        if new_parent_id in {r["id"] for r in subtree}:
            return {"error": "Non puoi spostare un nodo dentro se stesso o un suo discendente"}, 409

        # una banana con codice progetto sta solo in un albero con lo stesso codice o in uno
        # senza codice (personale); vale anche per quelle dentro un ramo che si sposta
        tree_code = ProjectCodes().inner(new_parent_id)
        conflicts = conflicting_received_codes(subtree, tree_code, moved_id=task_id)
        if conflicts:
            banana, code = conflicts[0]
            return {"error": f"La banana «{banana['title']}» è del progetto {code}: non può stare in un albero del progetto {tree_code}"}, 409

    if task[parent_column] == new_parent_id:
        return {"status": "ok"}

    old_parent_id = task[parent_column]
    # un nodo radice con codice progetto che smette di essere radice (guadagna un padre)
    # perde il codice nello stesso momento — simmetrico al "lo perde se spostato fuori da
    # un progetto codificato": il codice ha senso solo su un nodo che resta radice
    if executor_placement:
        statements = [("UPDATE tasks SET executor_parent_id = ? WHERE id = ?", (new_parent_id, task_id))]
    elif task["project_code"] is not None and new_parent_id is not None:
        statements = [("UPDATE tasks SET parent_id = ?, project_code = NULL WHERE id = ?", (new_parent_id, task_id))]
    else:
        statements = [("UPDATE tasks SET parent_id = ? WHERE id = ?", (new_parent_id, task_id))]

    # se il nuovo padre era una foglia, diventa un ramo: stessa transizione già
    # usata in create_task quando una foglia guadagna il primo figlio
    if new_parent is not None and new_parent["children_count"] == 0:
        statements.append((
            "UPDATE tasks SET status = NULL, focus = 0, label = NULL, assegnato = NULL, estimated_days = NULL WHERE id = ?",
            (new_parent_id,),
        ))
        statements.append((
            "DELETE FROM task_dependencies WHERE task_id = ? OR depends_on_id = ?",
            (new_parent_id, new_parent_id),
        ))
        # come in create_task: il primo figlio, se è una foglia senza date, eredita quelle del padre
        if task["children_count"] == 0 and task["execution_date"] is None and task["deadline"] is None:
            statements.append((
                "UPDATE tasks SET execution_date = ?, deadline = ? WHERE id = ?",
                (new_parent["execution_date"], new_parent["deadline"], task_id),
            ))

    execute_transaction(statements)

    # sia il vecchio sia il nuovo padre perdono/guadagnano un figlio: il rollup delle
    # date va ricalcolato per entrambi (ognuno propaga poi verso i propri antenati); il
    # vecchio, se è rimasto senza figli, torna anche foglia (vedi after_child_removed)
    after_child_removed(old_parent_id)
    if new_parent_id is not None:
        recompute_rollup_dates(new_parent_id)

    return {"status": "ok"}


@app.route("/tasks/<int:task_id>", methods=["DELETE"])
@notifies_outcome_changes
def delete_task(task_id):
    task = get_task(task_id)
    if task is not None:
        is_superuser = current_user_is_superuser()
        # una delega non ancora accettata il committente può semplicemente ritirarla
        # eliminando il task: sparisce, senza notifiche a nessuno
        def is_own_pending_delegation(t):
            return t["committente_user_id"] == current_user_id() and t["delegation_status"] == DELEGATION_IN_ATTESA

        if task["executor_user_id"] is not None:
            # un task delegato già accettato non è mai eliminabile: né dal suo esecutore, che
            # pure ne è owner, né dal committente (che deve prima annullare la delega) — solo
            # un superuser può farlo
            if not is_superuser and not is_own_pending_delegation(task):
                if task["committente_user_id"] == current_user_id():
                    return {"error": "Annulla prima la delega: l'esecutore verrà avvisato"}, 409
                return {"error": "Solo un utente superuser può eliminare un task delegato"}, 403
        elif task["owner_id"] != current_user_id():
            # un superuser può eliminare qualunque nodo di qualunque utente, non solo i
            # propri (vedi "SUPERUSER vede tutto il DB"): bypassa il controllo di ownership
            if not is_superuser:
                return {"error": "Task non trovato"}, 404
        elif task["ticket_owner_id"] is not None and task["label"] == "CHIUSO":
            # un ticket chiuso (completato e confermato) resta nel log permanente del
            # committente, come richiesto: eliminabile solo finché è ancora "in bozza" (mai
            # stato chiuso) — es. appena creato, oppure rifiutato/interrotto dall'esecutore e
            # tornato APERTO in attesa di essere modificato e reinviato
            if not is_superuser:
                return {"error": "Una banana chiusa non può essere eliminata"}, 403

        # un ramo che contiene deleghe ancora aperte non si cancella: sarebbe come annullare
        # un'attività chiesta a un collega senza avvisarlo. Vale per il committente (deleghe
        # dentro un suo ramo) e per l'esecutore (banane ricevute sistemate sotto un suo
        # ramo). Fanno eccezione le deleghe ancora in attesa del committente stesso, che
        # spariscono col ramo; quelle chiuse e confermate se ne vanno col ramo del
        # committente, mentre da un ramo dell'esecutore tornano radice per lui (ON DELETE
        # SET NULL su executor_parent_id)
        if not is_superuser:
            outcomes = get_delegation_outcomes()
            blocking = [
                d for d in get_subtree_rows(task_id)
                if d["id"] != task_id and is_open_delegation(d, outcomes) and not is_own_pending_delegation(d)
            ]
            if blocking:
                titles = ", ".join(f"«{d['title']}»" for d in blocking[:5])
                more = f" e altre {len(blocking) - 5}" if len(blocking) > 5 else ""
                return {
                    "error": f"Il ramo contiene deleghe ancora aperte ({titles}{more}): annullale o chiudile prima di eliminarlo"
                }, 409
    parents = rollup_parents(task) if task is not None else []

    # una banana agganciata ancora in attesa non è figlia (via parent_id) di nessun nodo
    # dell'esecutore, quindi il CASCADE la prende solo dal ramo del committente, come
    # serve. ON DELETE CASCADE elimina automaticamente sotto-albero, messaggi e dipendenze
    execute_db("DELETE FROM tasks WHERE id = ?", (task_id,))

    # un genitore (uno per albero, per una banana agganciata) che ha appena perso il suo
    # ultimo figlio torna foglia, e il rollup delle date va ricalcolato senza di lui
    for pid in parents:
        after_child_removed(pid)

    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/ancestors", methods=["GET"])
def get_ancestors(task_id):
    if require_visible_task(task_id) is None:
        return {"error": "Task non trovato"}, 404
    # get_ancestor_ids segue entrambe le catene di una banana agganciata: qui restano solo
    # gli antenati che il viewer vede davvero (i suoi nodi)
    ancestor_ids = get_ancestor_ids(task_id)
    if not ancestor_ids:
        return jsonify([])
    placeholders = ",".join("?" * len(ancestor_ids))
    visible = {
        r["id"] for r in query_db(
            f"SELECT id FROM tasks WHERE id IN ({placeholders}) AND (owner_id = ? OR committente_user_id = ?)",
            [*ancestor_ids, current_user_id(), current_user_id()],
        )
    }
    return jsonify([a for a in ancestor_ids if a in visible])


# ---------------------------------------------------------------------------
# Delega API — COMMITTENTE: chi delega; ESECUTORE: chi riceve. L'ownership passa
# subito all'esecutore alla delega (non solo dopo l'accettazione): è quello che
# rende gratuita tutta la visibilità dell'esecutore (il filtro owner_id esistente
# gli dà già tutto), mentre il committente vede il solo nodo delegato in sola
# lettura tramite committente_user_id, mai i suoi discendenti.
# ---------------------------------------------------------------------------

@app.route("/users", methods=["GET"])
def get_users():
    users = query_db(
        "SELECT id, username FROM users WHERE id != ? ORDER BY username COLLATE NOCASE",
        [current_user_id()],
    )
    return jsonify(users)


@app.route("/tasks/<int:task_id>/delegate", methods=["POST"])
def delegate_task(task_id):
    task = require_owned_task(task_id)
    if task is None:
        return {"error": "Task non trovato"}, 404
    data = request.get_json() or {}
    executor_username = (data.get("executor_username") or "").strip() or None
    external_name = data.get("external_name")
    try:
        external_name = validate_assegnato(external_name)
    except ValueError as e:
        return {"error": str(e)}, 400

    if not executor_username and not external_name:
        # nessuno dei due campi: ritira la delega esterna. Non è una vera interazione con un
        # altro utente (solo un promemoria "aspetto un input esterno"), quindi si ritira in
        # ogni momento, qualunque sia lo stato del task (anche chiuso): niente controlli
        # su label/deadline. Una delega interna attiva invece non si disconnette così — ha i
        # suoi percorsi (withdraw/cancel lato committente, Rifiuta/Interrompi lato esecutore)
        if task["executor_user_id"] is not None:
            return {"error": "Usa Ritira/Annulla delega, una delega interna non si revoca da qui"}, 409
        execute_db(
            "UPDATE tasks SET assegnato = NULL, committente_user_id = NULL, executor_user_id = NULL, "
            "delegation_status = NULL, delegation_notice = NULL WHERE id = ?",
            (task_id,),
        )
        return {"status": "ok"}

    if task["children_count"] > 0:
        return {"error": "Solo una foglia può essere delegata"}, 409
    if task["label"] != "APERTO":
        return {"error": "Solo una foglia APERTA può essere delegata"}, 409
    if task["deadline"] is None:
        return {"error": "Serve una deadline già impostata per poter delegare"}, 409

    if executor_username and external_name:
        return {"error": "Compila solo uno dei due campi (Interna o Esterna)"}, 400

    if executor_username:
        executor = query_one("SELECT id FROM users WHERE username = ?", [executor_username])
        if executor is None:
            return {"error": "Utente non trovato"}, 404
        if executor["id"] == current_user_id():
            return {"error": "Non puoi delegare un task a te stesso"}, 400
        # "Delega come banana": la foglia stessa diventa una banana agganciata (resta dov'è
        # nell'albero del committente, l'esecutore la sistema nel proprio dopo averla
        # accettata); su una radice diventa di fatto una banana solitaria. Senza il flag
        # ticket_owner_id resta com'è (una banana rifiutata e ridelegata resta una banana)
        ticket_owner_id = current_user_id() if data.get("as_ticket") else task["ticket_owner_id"]
        # le dipendenze restano (in entrambi i versi): l'esecutore vede quelle verso task del
        # committente come external_dependencies (vedi /tasks) e può toglierle salvando il form;
        # il committente le toglie con DELETE /tasks/<id>/dependencies/<dep_id>
        statements = [
            (
                """
                UPDATE tasks SET
                    owner_id = ?, committente_user_id = ?, executor_user_id = ?,
                    delegation_status = ?, delegation_notice = NULL, assegnato = NULL, focus = 0,
                    ticket_owner_id = ?
                WHERE id = ?
                """,
                (executor["id"], current_user_id(), executor["id"], DELEGATION_IN_ATTESA, ticket_owner_id, task_id),
            ),
            *notification_statements(
                {**task, "committente_user_id": current_user_id(), "executor_user_id": executor["id"]},
                executor["id"], current_user_id(), "delega_ricevuta",
            ),
        ]
        execute_transaction(statements)
        return {"status": "ok"}

    execute_db(
        """
        UPDATE tasks SET
            assegnato = ?, committente_user_id = NULL, executor_user_id = NULL,
            delegation_status = NULL, delegation_notice = NULL
        WHERE id = ?
        """,
        (external_name, task_id),
    )
    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/accept-delegation", methods=["POST"])
def accept_delegation(task_id):
    task = get_task(task_id)
    if task is None or task["executor_user_id"] != current_user_id() or task["delegation_status"] != DELEGATION_IN_ATTESA:
        return {"error": "Task non trovato"}, 404
    execute_transaction([
        ("UPDATE tasks SET delegation_status = ? WHERE id = ?", (DELEGATION_ACCETTATA, task_id)),
        *notification_statements(task, task["committente_user_id"], current_user_id(), "delega_accettata"),
        *decision_taken_statements(task_id, "delega_ricevuta"),
    ])
    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/accept-as-ticket", methods=["POST"])
def accept_delegation_as_ticket(task_id):
    """Variante di accept-delegation: l'esecutore accetta e la trasforma in una banana
    agganciata. Per il committente non cambia nulla di strutturale (il task resta dov'è nel
    suo albero, parent_id invariato, e compare anche nella sua vista Banane); l'esecutore
    ottiene la libertà di sistemarla nel proprio albero (executor_parent_id, vedi
    move_task) — utile quando riconosce che è un pezzo di un progetto già delegatogli, o
    vuole raggruppare più deleghe dello stesso committente."""
    task = get_task(task_id)
    if task is None or task["executor_user_id"] != current_user_id() or task["delegation_status"] != DELEGATION_IN_ATTESA:
        return {"error": "Task non trovato"}, 404
    if task["ticket_owner_id"] is not None:
        return {"error": "È già una banana"}, 409

    execute_transaction([
        (
            "UPDATE tasks SET ticket_owner_id = ?, delegation_status = ? WHERE id = ?",
            (task["committente_user_id"], DELEGATION_ACCETTATA, task_id),
        ),
        *notification_statements(task, task["committente_user_id"], current_user_id(), "delega_accettata"),
        *decision_taken_statements(task_id, "delega_ricevuta"),
    ])
    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/decline-delegation", methods=["POST"])
@notifies_outcome_changes
def decline_delegation(task_id):
    """Restituisce il task al committente: stessa transizione sia per il rifiuto di una
    delega non ancora accettata sia per l'interruzione volontaria di una già accettata —
    cambia solo l'etichetta del bottone mostrata dal frontend in base allo stato. Bloccata
    se l'esecutore ha già costruito una discendenza propria sotto il nodo: restituirlo
    lascerebbe quei figli (ancora suoi) appesi sotto un nodo tornato del committente."""
    task = get_task(task_id)
    if task is None or task["executor_user_id"] != current_user_id():
        return {"error": "Task non trovato"}, 404
    if task["children_count"] > 0:
        return {
            "error": "Non è possibile restituire un task delegato che ha già una propria discendenza"
        }, 409
    if task["completion_pending"]:
        return {"error": "Il completamento aspetta la conferma del committente: riapri prima il task"}, 409
    notification_type = (
        "delega_rifiutata" if task["delegation_status"] == DELEGATION_IN_ATTESA else "delega_interrotta"
    )
    execute_transaction([
        (
            """
            UPDATE tasks SET
                owner_id = ?, committente_user_id = NULL, executor_user_id = NULL,
                delegation_status = NULL, delegation_notice = NULL, executor_parent_id = NULL
            WHERE id = ?
            """,
            (task["committente_user_id"], task_id),
        ),
        *notification_statements(task, task["committente_user_id"], current_user_id(), notification_type),
        *decision_taken_statements(task_id, "delega_ricevuta"),
    ])
    # una banana agganciata che l'esecutore aveva sistemato nel proprio albero ne esce
    after_child_removed(task["executor_parent_id"])
    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/dependencies", methods=["POST"])
def add_dependency(task_id):
    """Aggiunge una sola dipendenza. Serve al committente di una foglia delegata (form in
    sola lettura per lui): può farle aspettare un suo task senza ritirare la delega. Stesse
    regole del Salva (validate_dependencies: target propri o delegati da sé, niente cicli né
    antenati), solo su una foglia APERTA."""
    task = get_task(task_id)
    me = current_user_id()
    if task is None or me not in (task["owner_id"], task["committente_user_id"]):
        return {"error": "Task non trovato"}, 404
    if task["children_count"] > 0 or task["label"] != "APERTO":
        return {"error": "Si possono aggiungere dipendenze solo a una foglia aperta"}, 409
    try:
        dep_id = int((request.get_json() or {}).get("depends_on_id"))
    except (TypeError, ValueError):
        return {"error": "depends_on_id mancante"}, 400
    current = get_dependency_ids(task_id)
    if dep_id in current:
        return {"status": "ok"}
    try:
        validate_dependencies(task_id, current + [dep_id])
    except ValueError as e:
        return {"error": str(e)}, 400
    execute_db("INSERT INTO task_dependencies (task_id, depends_on_id) VALUES (?, ?)", (task_id, dep_id))
    return {"status": "ok"}, 201


@app.route("/tasks/<int:task_id>/dependencies/<int:dep_id>", methods=["DELETE"])
def remove_dependency(task_id, dep_id):
    """Toglie una sola dipendenza. Serve al committente di una foglia delegata, che non può
    salvare il form (per lui è in sola lettura) ma deve poter togliere un vincolo messo da
    lui senza ritirare la delega; l'owner (anche l'esecutore) può usarla allo stesso modo."""
    task = get_task(task_id)
    me = current_user_id()
    if task is None or me not in (task["owner_id"], task["committente_user_id"]):
        return {"error": "Task non trovato"}, 404
    execute_db("DELETE FROM task_dependencies WHERE task_id = ? AND depends_on_id = ?", (task_id, dep_id))
    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/withdraw-delegation", methods=["POST"])
@notifies_outcome_changes
def withdraw_delegation(task_id):
    """Il committente ritira una delega (banana o normale) non ancora accettata, ad esempio
    fatta per sbaglio: il task torna una sua foglia normale, al suo posto, con le modifiche
    fatte nel frattempo. Nessun avviso all'esecutore (non l'aveva ancora presa in carico).
    Una banana senza posto nell'albero del committente (solitaria, parent_id NULL) resta una
    banana non assegnata, ridelegabile dalla vista Banane — come dopo un rifiuto."""
    task = get_task(task_id)
    if task is None or task["committente_user_id"] != current_user_id():
        return {"error": "Task non trovato"}, 404
    if task["delegation_status"] != DELEGATION_IN_ATTESA:
        return {"error": "La delega è già stata accettata: usa Annulla delega"}, 409
    if task["children_count"] > 0:
        return {"error": "L'esecutore ha già aggiunto delle sotto-attività: non si può ritirare"}, 409
    ticket_owner_id = task["ticket_owner_id"] if task["parent_id"] is None else None
    execute_db(
        """
        UPDATE tasks SET
            owner_id = ?, committente_user_id = NULL, executor_user_id = NULL,
            delegation_status = NULL, delegation_notice = NULL, executor_parent_id = NULL,
            ticket_owner_id = ?
        WHERE id = ?
        """,
        (current_user_id(), ticket_owner_id, task_id),
    )
    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/cancel-delegation", methods=["POST"])
@notifies_outcome_changes
def cancel_delegation(task_id):
    """Il committente annulla una delega già accettata (banana o delega normale): il lavoro
    non serve più. L'esecutore non perde nulla: il task diventa un'attività sua personale,
    nello stesso stato e nella stessa posizione del suo albero (per una banana agganciata
    quella che le aveva dato lui, altrimenti una radice), e riceve una notifica; la prima
    Configurazione aperta gli spiega cosa è successo (cancel_notice_from). Per il committente sparisce dall'albero e dalla vista Banane.
    Prima dell'accettazione non serve: il committente elimina semplicemente il task."""
    task = get_task(task_id)
    if task is None or task["committente_user_id"] != current_user_id():
        return {"error": "Task non trovato"}, 404
    if task["delegation_status"] != DELEGATION_ACCETTATA:
        return {"error": "La delega non è ancora stata accettata: usa Ritira delega"}, 409
    if task["completion_pending"]:
        return {"error": "Il completamento aspetta la tua conferma: confermalo o rifiutalo"}, 409
    if not is_open_delegation(task, get_delegation_outcomes()):
        return {"error": "La delega è già chiusa"}, 409

    # il codice progetto resta al committente: il task diventa un'attività personale
    anchored = is_anchored_delegation(task)
    new_parent_id = task["executor_parent_id"] if executor_has_own_position(task) else task["parent_id"]
    execute_transaction([
        (
            """
            UPDATE tasks SET
                parent_id = ?, executor_parent_id = NULL, project_code = NULL,
                committente_user_id = NULL, executor_user_id = NULL,
                delegation_status = NULL, delegation_notice = NULL, completion_pending = 0,
                completion_decision = NULL, ticket_owner_id = NULL, cancel_notice_from = ?
            WHERE id = ?
            """,
            (new_parent_id, current_user_id(), task_id),
        ),
        *notification_statements(task, task["executor_user_id"], current_user_id(), "delega_annullata"),
    ])
    if anchored:
        # il ramo del committente perde il figlio: torna foglia se vuoto, rollup ricalcolato
        after_child_removed(task["parent_id"])
    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/ack-cancel-notice", methods=["POST"])
def ack_cancel_notice(task_id):
    task = require_owned_task(task_id)
    if task is None:
        return {"error": "Task non trovato"}, 404
    execute_db("UPDATE tasks SET cancel_notice_from = NULL WHERE id = ?", (task_id,))
    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/confirm-completion", methods=["POST"])
def confirm_completion(task_id):
    """Il committente conferma che il completamento segnato dall'esecutore è conforme:
    il task resta chiuso/COMPLETATO com'era, si spegne solo l'attesa di conferma. Su un ramo
    (task scomposto dall'esecutore) la decisione va ricordata a parte, vedi
    branch_completion_statements."""
    task = get_task(task_id)
    if task is None or task["committente_user_id"] != current_user_id() or not task["completion_pending"]:
        return {"error": "Task non trovato"}, 404
    execute_transaction([
        (
            "UPDATE tasks SET completion_pending = 0, completion_decision = ? WHERE id = ?",
            ("confermato" if task["children_count"] > 0 else None, task_id),
        ),
        *notification_statements(task, task["executor_user_id"], current_user_id(), "completamento_accettato"),
        *decision_taken_statements(task_id, "attivita_completata"),
    ])
    return {"status": "ok"}


@app.route("/tasks/<int:task_id>/reject-completion", methods=["POST"])
@notifies_outcome_changes
def reject_completion(task_id):
    """Il committente rifiuta il completamento segnato dall'esecutore: il task torna
    APERTO (stesso percorso generico di qualunque riapertura), di nuovo attivo per
    l'esecutore — nessuna dipendenza pregressa viene ripristinata, stesso limite accettato
    di ogni riapertura di un task chiuso. Se l'esecutore l'aveva scomposto i figli non si
    toccano (sta a lui riaprirne uno o aggiungerne): il rifiuto resta segnato sul ramo, che
    torna aperto per il committente finché non viene completato di nuovo."""
    task = get_task(task_id)
    if task is None or task["committente_user_id"] != current_user_id() or not task["completion_pending"]:
        return {"error": "Task non trovato"}, 404
    execute_transaction([
        ("UPDATE tasks SET completion_pending = 0, completion_decision = 'rifiutato' WHERE id = ?", (task_id,))
        if task["children_count"] > 0 else
        ("UPDATE tasks SET label = 'APERTO', status = NULL, completion_pending = 0 WHERE id = ?", (task_id,)),
        *notification_statements(task, task["executor_user_id"], current_user_id(), "completamento_rifiutato"),
        *decision_taken_statements(task_id, "attivita_completata"),
    ])
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Centro notifiche (tendina sotto il nome utente, vedi static/js/notifications.js). Le
# notifiche nascono dentro le route delle azioni, con notification_statements(); qui si
# leggono e si segnano come lette. Ognuno vede solo le proprie. Quelle che aspettano una
# decisione (PENDING_DECISION_SQL) risultano da leggere qualunque sia is_read, e le due route
# di lettura le saltano senza errore.
# ---------------------------------------------------------------------------

@app.route("/notifications", methods=["GET"])
def get_notifications():
    user_id = current_user_id()
    items = query_db(
        f"""
        SELECT n.id, n.type, n.task_id, n.task_title, n.project_title, n.is_read, n.created_at,
               ({PENDING_DECISION_SQL}) AS decision_pending,
               n.created_at <= datetime('now', 'localtime', ?) AS older_than_limit,
               u.username AS sender_username,
               -- il task può non esistere più, o non essere più visibile (es. delega ritirata)
               t.id IS NOT NULL AS task_available
        FROM notifications n
        JOIN users u ON u.id = n.sender_id
        LEFT JOIN tasks t ON t.id = n.task_id AND (t.owner_id = n.user_id OR t.committente_user_id = n.user_id)
        WHERE n.user_id = ?
        ORDER BY n.id DESC
        LIMIT ?
        """,
        [f"-{DECISION_OVERDUE_HOURS} hours", user_id, NOTIFICATIONS_LIMIT],
    )
    for item in items:
        older_than_limit = item.pop("older_than_limit")
        item["decision_overdue"] = int(item["decision_pending"] and older_than_limit)
        if item["decision_pending"]:
            item["is_read"] = 0
        item["message"] = NOTIFICATION_MESSAGES.get(item["type"], item["type"])
    unread = query_one(
        f"""
        SELECT COUNT(*) AS n FROM notifications n
        WHERE n.user_id = ? AND (n.is_read = 0 OR ({PENDING_DECISION_SQL}))
        """,
        [user_id],
    )["n"]
    return jsonify({"unread": unread, "items": items})


@app.route("/notifications/<int:notification_id>/read", methods=["POST"])
def read_notification(notification_id):
    execute_db(
        f"UPDATE notifications AS n SET is_read = 1 WHERE n.id = ? AND n.user_id = ? AND NOT ({PENDING_DECISION_SQL})",
        (notification_id, current_user_id()),
    )
    return {"status": "ok"}


@app.route("/notifications/read-all", methods=["POST"])
def read_all_notifications():
    """Segna come lette tutte le notifiche fino a up_to_id, la più recente che l'utente ha
    davanti: una arrivata nel frattempo, che non ha ancora visto, resta da leggere."""
    up_to_id = (request.get_json() or {}).get("up_to_id")
    if not isinstance(up_to_id, int):
        return {"error": "up_to_id mancante"}, 400
    execute_db(
        f"UPDATE notifications AS n SET is_read = 1 WHERE n.user_id = ? AND n.id <= ? AND NOT ({PENDING_DECISION_SQL})",
        (current_user_id(), up_to_id),
    )
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Vista "Carico di lavoro" (Fase 5) — unico endpoint che deliberatamente non è owner/
# committente-scoped: chiunque loggato vede, di chiunque altro, titolo/date/status/stima
# dei SOLI task con un codice progetto (aziendali), mai descrizione/messaggi/dipendenze/
# checklist. I task personali (senza codice) restano privati come ovunque nell'app, anche
# per l'utente stesso — vedi discussione di progetto.
# ---------------------------------------------------------------------------

@app.route("/workload", methods=["GET"])
def get_workload():
    tasks = query_db(
        "SELECT t.*, (SELECT COUNT(*) FROM tasks c WHERE c.parent_id = t.id OR c.executor_parent_id = t.id) AS children_count FROM tasks t"
    )
    tasks_by_id = {t["id"]: t for t in tasks}
    children_by_parent = {}
    for t in tasks:
        if t["parent_id"] is not None:
            children_by_parent.setdefault(t["parent_id"], []).append(t)

    deps_by_task = {}
    for r in query_db("SELECT task_id, depends_on_id FROM task_dependencies"):
        deps_by_task.setdefault(r["task_id"], []).append(r["depends_on_id"])

    resolution_cache = {}
    today = date.today().isoformat()
    for t in tasks:
        if t["label"] == "APERTO":
            dep_statuses = [
                # una dipendenza fuori dai task visibili (task del committente da cui dipende
                # una foglia delegata) conta come non risolta: quelle risolte vengono già
                # cancellate da cleanup_resolved_dependencies
                resolve_dependency_status(d, tasks_by_id, children_by_parent, resolution_cache)
                if d in tasks_by_id else None
                for d in deps_by_task.get(t["id"], [])
            ]
            t["status"] = compute_open_status(
                t["execution_date"], t["deadline"], t["assegnato"], dep_statuses, today,
                is_delegated_internally=t["executor_user_id"] is not None,
            )
        # CHIUSO: lo status resta quello reale già in colonna (SELECT t.* iniziale).
        # Ramo (label NULL): la colonna è già NULL di suo, nessun tocco necessario.

    today_date = date.today()
    carico_cache = {}
    codes = ProjectCodes()
    users_by_id = {u["id"]: u["username"] for u in query_db("SELECT id, username FROM users")}

    entries_by_executor = {}
    own_projects_by_owner = {}
    for t in tasks:
        if t["executor_user_id"] is not None:
            project_code = codes.origin(t["id"])
            if project_code is None:
                continue  # task delegato ma senza codice progetto: non è "aziendale", escluso
            if t["status"] in CLOSED_STATUSES:
                continue  # non piu' "carico di lavoro attuale"
            entries_by_executor.setdefault(t["executor_user_id"], []).append({
                "id": t["id"],
                "owner_id": t["owner_id"],
                "project_code": project_code,
                "title": t["title"],
                "avanzamento": compute_avanzamento(t["execution_date"], t["deadline"]),
                "carico_lavoro": compute_carico_lavoro_rollup(t["id"], tasks_by_id, children_by_parent, carico_cache, today_date),
                "leaves": collect_active_leaves(t["id"], tasks_by_id, children_by_parent),
                "status": t["status"],
                "committente_username": users_by_id.get(t["committente_user_id"]),
                "executor_username": users_by_id.get(t["executor_user_id"]),
                "execution_date": t["execution_date"],
                "deadline": t["deadline"],
            })
        elif t["parent_id"] is None and t["project_code"] is not None and t["committente_user_id"] is None:
            own_projects_by_owner.setdefault(t["owner_id"], []).append({
                "id": t["id"],
                "owner_id": t["owner_id"],
                "project_code": t["project_code"],
                "title": t["title"],
                "avanzamento": compute_avanzamento(t["execution_date"], t["deadline"]),
                "carico_lavoro": compute_carico_lavoro_rollup(t["id"], tasks_by_id, children_by_parent, carico_cache, today_date),
                "leaves": collect_active_leaves(t["id"], tasks_by_id, children_by_parent),
                "status": t["status"],
                "committente_username": None,
                "executor_username": users_by_id.get(t["owner_id"]),
                "execution_date": t["execution_date"],
                "deadline": t["deadline"],
            })

    def sort_key(entry):
        return entry["deadline"] or "9999-99-99"

    users = []
    for u in query_db("SELECT id, username FROM users ORDER BY username COLLATE NOCASE"):
        delegated = sorted(entries_by_executor.get(u["id"], []), key=sort_key)
        own_projects = sorted(own_projects_by_owner.get(u["id"], []), key=sort_key)
        # un progetto con codice che l'utente si è creato per sé conta comunque nel carico
        # aggregato: avendo un codice è "approvato" dall'azienda, quindi è come se fosse
        # delegato da una decisione strategica esterna al software, non un task personale
        all_entries = delegated + own_projects
        # compute_carico_lavoro_rollup non ritorna mai None (una foglia senza stima, IN LISTA
        # o chiusa contribuisce semplicemente 0, vedi _leaf_carico_lavoro): la somma aggregata
        # è quindi una semplice somma, senza bisogno di ignorare voci mancanti
        workload_today = round(sum(e["carico_lavoro"] for e in all_entries), 1)
        users.append({
            "id": u["id"],
            "username": u["username"],
            "delegated_count": len(all_entries),
            "workload_today": workload_today,
            "delegated": delegated,
            "own_projects": own_projects,
        })

    return jsonify(users)


# ---------------------------------------------------------------------------
# Messaggi API — la chat di un nodo, condivisa fra committente ed esecutore se è delegato
# ---------------------------------------------------------------------------

# il task richiesto e i suoi discendenti (parametri: task_id, utente)
MESSAGES_SUBTREE_SQL = """
    WITH RECURSIVE subtree(id, owner_id) AS (
        SELECT id, owner_id FROM tasks WHERE id = ?
        UNION
        SELECT t.id, t.owner_id FROM tasks t
        JOIN subtree s ON t.parent_id = s.id OR t.executor_parent_id = s.id
        -- si ferma ai confini di ownership: un nodo delegato può avere discendenti
        -- di un altro owner (creati dall'esecutore), mai visibili a chi ha chiesto
        -- il sottoalbero se non è lui stesso quell'owner
        WHERE s.owner_id = ?
    )
"""


def message_text_from_request():
    text = (request.get_json() or {}).get("text")
    return text.strip() if isinstance(text, str) else ""


def new_message_statements(task, text, reply_to_id=None, forwarded_from=None):
    """Il messaggio e, su un task delegato, l'avviso all'altra parte (committente o esecutore)."""
    recipient_id = (
        task["executor_user_id"] if task["committente_user_id"] == current_user_id() else task["committente_user_id"]
    )
    return [(
        "INSERT INTO messages (task_id, author_id, text, reply_to_id, forwarded_from) VALUES (?, ?, ?, ?, ?)",
        (task["id"], current_user_id(), text, reply_to_id, forwarded_from),
    ), *notification_statements(task, recipient_id, current_user_id(), "nota")]


@app.route("/tasks/<int:task_id>/messages", methods=["GET"])
def get_messages(task_id):
    """I messaggi del task, dal più vecchio; con ?subtree=1 anche quelli dei discendenti."""
    if require_visible_task(task_id) is None:
        return {"error": "Task non trovato"}, 404
    if request.args.get("subtree") == "1":
        prefix, where, params = MESSAGES_SUBTREE_SQL, "m.task_id IN (SELECT id FROM subtree)", [task_id, current_user_id()]
    else:
        prefix, where, params = "", "m.task_id = ?", [task_id]
    rows = query_db(
        f"""
        {prefix}
        SELECT m.id, m.task_id, m.author_id, COALESCE(u.username, m.author_name, '?') AS author,
               m.text, m.created_at, m.edited_at IS NOT NULL AS edited, m.deleted_at IS NOT NULL AS deleted,
               m.forwarded_from, m.reply_to_id,
               COALESCE(ru.username, r.author_name, '?') AS reply_author,
               substr(r.text, 1, 300) AS reply_text, r.deleted_at IS NOT NULL AS reply_deleted
        FROM messages m
        LEFT JOIN users u ON u.id = m.author_id
        LEFT JOIN messages r ON r.id = m.reply_to_id
        LEFT JOIN users ru ON ru.id = r.author_id
        WHERE {where}
        ORDER BY m.created_at, m.id
        """,
        params,
    )
    for row in rows:
        reply = {
            "id": row["reply_to_id"], "author": row.pop("reply_author"),
            "text": row.pop("reply_text"), "deleted": row.pop("reply_deleted"),
        }
        row["reply_to"] = reply if row.pop("reply_to_id") is not None else None
    return jsonify(rows)


@app.route("/tasks/<int:task_id>/chats", methods=["GET"])
def get_chats(task_id):
    """I nodi del sottoalbero (compreso quello richiesto) che hanno messaggi, con l'ultimo di
    ciascuno; dal più recente."""
    if require_visible_task(task_id) is None:
        return {"error": "Task non trovato"}, 404
    return jsonify(query_db(
        f"""
        {MESSAGES_SUBTREE_SQL}
        SELECT l.task_id, t.title, l.author_id, COALESCE(u.username, l.author_name, '?') AS author,
               substr(l.text, 1, 200) AS text, l.created_at
        FROM (
            SELECT m.*, ROW_NUMBER() OVER (PARTITION BY m.task_id ORDER BY m.created_at DESC, m.id DESC) AS n
            FROM messages m
            WHERE m.task_id IN (SELECT id FROM subtree) AND m.deleted_at IS NULL
        ) l
        JOIN tasks t ON t.id = l.task_id
        LEFT JOIN users u ON u.id = l.author_id
        WHERE l.n = 1
        ORDER BY l.created_at DESC, l.id DESC
        """,
        [task_id, current_user_id()],
    ))


@app.route("/tasks/<int:task_id>/messages", methods=["POST"])
def add_message(task_id):
    text = message_text_from_request()
    if not text:
        return {"error": "Messaggio vuoto"}, 400
    task = require_visible_task(task_id)
    if task is None:
        return {"error": "Task non trovato"}, 404
    reply_to_id = request.get_json().get("reply_to_id")
    if reply_to_id is not None:
        original = get_visible_message(reply_to_id) if isinstance(reply_to_id, int) else None
        if original is None or original["task_id"] != task_id:
            return {"error": "Il messaggio a cui rispondi non esiste più"}, 400
    execute_transaction(new_message_statements(task, text, reply_to_id=reply_to_id))
    return {"status": "ok"}, 201


@app.route("/messages/<int:message_id>", methods=["PUT"])
def update_message(message_id):
    text = message_text_from_request()
    if not text:
        return {"error": "Messaggio vuoto"}, 400
    message = get_visible_message(message_id)
    if message is None:
        return {"error": "Messaggio non trovato"}, 404
    if message["author_id"] != current_user_id():
        return {"error": "Puoi modificare solo i tuoi messaggi"}, 403
    if text != message["text"]:
        execute_db(
            "UPDATE messages SET text = ?, edited_at = datetime('now', 'localtime') WHERE id = ?",
            (text, message_id),
        )
    return {"status": "ok"}


@app.route("/messages/<int:message_id>", methods=["DELETE"])
def delete_message(message_id):
    """Il testo sparisce davvero, la riga resta: in chat si vede "Messaggio eliminato"."""
    message = get_visible_message(message_id)
    if message is None:
        return {"error": "Messaggio non trovato"}, 404
    if message["author_id"] != current_user_id():
        return {"error": "Puoi eliminare solo i tuoi messaggi"}, 403
    execute_db(
        "UPDATE messages SET text = '', deleted_at = datetime('now', 'localtime') WHERE id = ?", (message_id,)
    )
    return {"status": "ok"}


@app.route("/messages/<int:message_id>/forward", methods=["POST"])
def forward_message(message_id):
    """Copia il messaggio nella chat di un altro nodo, ricordando l'autore originale."""
    message = get_visible_message(message_id)
    if message is None:
        return {"error": "Messaggio non trovato"}, 404
    target_id = (request.get_json() or {}).get("task_id")
    target = require_visible_task(target_id) if isinstance(target_id, int) else None
    if target is None:
        return {"error": "Task non trovato"}, 404
    execute_transaction(new_message_statements(
        target, message["text"], forwarded_from=message["forwarded_from"] or message["author"]
    ))
    return {"status": "ok"}, 201


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg"}


def open_file_in_foreground(path):
    """Apre `path` con l'app predefinita e prova a portarla in primo piano.

    os.startfile() da solo lascia la nuova finestra in background: chi la apre è il
    processo Flask (mai in primo piano), non l'utente con un doppio click, quindi Windows
    nega il primo piano per il suo meccanismo anti "focus stealing". ShellExecuteExW
    restituisce l'handle del processo appena creato, che permette di chiamare
    AllowSetForegroundWindow — il modo corretto/documentato per delegare il permesso di
    andare in primo piano a un processo appena avviato (l'app deve comunque richiederlo da
    sé all'avvio, cosa che la stragrande maggioranza delle app fa in automatico).
    """
    import ctypes
    from ctypes import wintypes

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SW_SHOWNORMAL = 1

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", ctypes.c_ulong),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hKeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(sei)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "open"
    sei.lpFile = path
    sei.nShow = SW_SHOWNORMAL

    ok = ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        raise OSError(ctypes.WinError().strerror)

    if sei.hProcess:
        try:
            pid = ctypes.windll.kernel32.GetProcessId(sei.hProcess)
            ctypes.windll.user32.AllowSetForegroundWindow(pid)
        finally:
            ctypes.windll.kernel32.CloseHandle(sei.hProcess)


@app.route("/notes/open-path", methods=["POST"])
def open_note_path():
    data = request.get_json() or {}
    path = data.get("path", "")
    if not path or not os.path.exists(path):
        return {"error": "Percorso non trovato"}, 404
    try:
        open_file_in_foreground(path)
    except OSError as e:
        return {"error": str(e)}, 500
    return {"status": "ok"}


@app.route("/notes/preview", methods=["GET"])
def preview_note_path():
    path = request.args.get("path", "")
    if not path or not os.path.isfile(path):
        return {"error": "File non trovato"}, 404
    if os.path.splitext(path)[1].lower() not in IMAGE_EXTENSIONS:
        return {"error": "Non è un'immagine"}, 400
    return send_file(path)


# ---------------------------------------------------------------------------
# Checklist (righe informali di pianificazione dentro un nodo, senza status:
# diventano task veri solo quando vengono trasformate in nodo figlio)
# ---------------------------------------------------------------------------

@app.route("/tasks/<int:task_id>/checklist", methods=["GET"])
def get_checklist(task_id):
    if require_owned_task(task_id) is None:
        return {"error": "Task non trovato"}, 404
    rows = query_db("SELECT * FROM checklist_items WHERE task_id = ?", [task_id])
    return jsonify(rows)


@app.route("/tasks/<int:task_id>/checklist", methods=["POST"])
def add_checklist_item(task_id):
    task = require_owned_task(task_id)
    if task is None:
        return {"error": "Task non trovato"}, 404
    if task["children_count"] > 0:
        return {"error": "La checklist è disponibile solo sulle foglie"}, 409

    data = request.get_json() or {}
    try:
        description = validate_checklist_description(data.get("description"))
        assegnato = validate_assegnato(data.get("assegnato"))
        execution_date = validate_date(data.get("execution_date"), "Data di esecuzione")
        deadline = validate_date(data.get("deadline"), "Deadline")
        if execution_date and deadline and deadline < execution_date:
            raise ValueError("La deadline non può essere precedente alla data di esecuzione")
    except ValueError as e:
        return {"error": str(e)}, 400

    new_id = execute_db(
        """
        INSERT INTO checklist_items (task_id, description, assegnato, execution_date, deadline)
        VALUES (?, ?, ?, ?, ?)
        """,
        (task_id, description, assegnato, execution_date, deadline),
    )
    item = query_one("SELECT * FROM checklist_items WHERE id = ?", [new_id])
    return jsonify(item), 201


@app.route("/checklist/<int:item_id>", methods=["PUT"])
def update_checklist_item(item_id):
    item = get_owned_checklist_item(item_id)
    if item is None:
        return {"error": "Voce non trovata"}, 404

    data = request.get_json() or {}
    fields = {}
    try:
        if "description" in data:
            fields["description"] = validate_checklist_description(data["description"])
        if "assegnato" in data:
            fields["assegnato"] = validate_assegnato(data["assegnato"])
        if "execution_date" in data:
            fields["execution_date"] = validate_date(data["execution_date"], "Data di esecuzione")
        if "deadline" in data:
            fields["deadline"] = validate_date(data["deadline"], "Deadline")
        if "completed" in data:
            fields["completed"] = 1 if data["completed"] else 0

        execution_date = fields.get("execution_date", item["execution_date"])
        deadline = fields.get("deadline", item["deadline"])
        if execution_date and deadline and deadline < execution_date:
            raise ValueError("La deadline non può essere precedente alla data di esecuzione")
    except ValueError as e:
        return {"error": str(e)}, 400

    if not fields:
        return {"error": "Nessun campo da aggiornare"}, 400

    set_clause = ", ".join(f"{key} = ?" for key in fields)
    execute_db(f"UPDATE checklist_items SET {set_clause} WHERE id = ?", (*fields.values(), item_id))
    return {"status": "ok"}


@app.route("/checklist/<int:item_id>", methods=["DELETE"])
def delete_checklist_item(item_id):
    if get_owned_checklist_item(item_id) is None:
        return {"error": "Voce non trovata"}, 404
    execute_db("DELETE FROM checklist_items WHERE id = ?", (item_id,))
    return "", 204


@app.route("/tasks/<int:task_id>/checklist/convert-all", methods=["POST"])
@notifies_outcome_changes
def convert_all_checklist_items(task_id):
    """Trasforma TUTTA la checklist di un task in altrettanti nodi figlio, in un
    colpo solo (mai una trasformazione parziale: coerente con la regola di fondo
    dell'app per cui si lavora solo sulle foglie — se la checklist non basta più,
    l'intera foglia diventa ramo). Ricalca la logica di create_task (inclusa la
    transizione "la foglia diventa ramo") ma è scritta a sé: niente refactor di
    create_task per condividerla, per non rischiare regressioni su un endpoint
    già solido."""
    parent = require_owned_task(task_id)
    if parent is None:
        return {"error": "Task non trovato"}, 404
    if parent["children_count"] == 0 and parent["label"] == "CHIUSO":
        return {"error": "Non è possibile creare sotto-attività da questa foglia (chiusa)"}, 409

    items = query_db("SELECT * FROM checklist_items WHERE task_id = ?", [task_id])
    if not items:
        return {"error": "Nessun elemento da trasformare"}, 400
    # come in create_task: se nessuna voce ha una data, la prima eredita quelle della foglia
    if parent["children_count"] == 0 and not any(i["execution_date"] or i["deadline"] for i in items):
        items[0].update(execution_date=parent["execution_date"], deadline=parent["deadline"])

    statements = []
    try:
        for item in items:
            title = validate_checklist_description(item["description"])
            assegnato = validate_assegnato(item["assegnato"])
            execution_date = item["execution_date"]
            deadline = item["deadline"]

            # a differenza di prima, qui NON si riempie più nulla con "oggi": se l'utente
            # non ha specificato nessuna delle due date sulla riga della checklist, la
            # foglia risultante le eredita entrambe vuote e ricade naturalmente in IN LISTA
            # (compute_open_status) — è la stessa identica logica già usata dalla finestra
            # di configurazione per non forzare mai una data non specificata dall'utente.
            # Se è specificata solo una delle due, l'altra si ricava a ±7 giorni da quella
            # (mai calcolata a partire da "oggi"): stessa finestra di una settimana usata
            # anche altrove nell'app per questo tipo di scarto EX/DL.
            if execution_date is not None and deadline is None:
                deadline = (date.fromisoformat(execution_date) + timedelta(days=7)).isoformat()
            elif deadline is not None and execution_date is None:
                execution_date = (date.fromisoformat(deadline) - timedelta(days=7)).isoformat()

            fields = {}
            if item["completed"]:
                label, status = "CHIUSO", STATUS_COMPLETATO
            else:
                label, status = "APERTO", None
                execution_date = enforce_open_task_rules(fields, execution_date, deadline, assegnato, [])

            statements.append((
                """
                INSERT INTO tasks (parent_id, owner_id, title, deadline, execution_date, assegnato, label, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, current_user_id(), title, deadline, execution_date, assegnato, label, status),
            ))
            statements.append(("DELETE FROM checklist_items WHERE id = ?", (item["id"],)))
    except ValueError as e:
        return {"error": str(e)}, 400

    # una foglia che diventa nodo padre perde status/focus/label e le sue dipendenze
    if parent["children_count"] == 0:
        statements.append((
            "UPDATE tasks SET status = NULL, focus = 0, label = NULL, assegnato = NULL, estimated_days = NULL WHERE id = ?",
            (task_id,),
        ))
        statements.append((
            "DELETE FROM task_dependencies WHERE task_id = ? OR depends_on_id = ?",
            (task_id, task_id),
        ))

    execute_transaction(statements)

    # i nuovi figli partecipano subito al rollup automatico delle date del padre
    recompute_rollup_dates(task_id)

    # una voce già completata diventa un figlio subito COMPLETATO: se questo risolve
    # il ramo (o uno dei suoi antenati), va rimosso dalle dipendenze di chi dipende da lui
    cleanup_resolved_dependencies(task_id)

    return {"status": "ok", "converted": len(items)}, 201


# ---------------------------------------------------------------------------
# Pianificazione oraria (lavagna usa-e-getta a blocchi di 15 minuti, scorrelata
# da status/EX/DL: solo un riferimento leggero per la giornata, mai uno storico)
# ---------------------------------------------------------------------------

@app.route("/planning", methods=["GET"])
def get_planning_blocks():
    # cancellazione "pigra" del passato: basta aprire/ricaricare la vista perché
    # i blocchi di giorni già trascorsi spariscano, nessun cron necessario
    execute_db("DELETE FROM planning_blocks WHERE day < date('now', 'localtime')")
    rows = query_db(
        """
        SELECT pb.* FROM planning_blocks pb JOIN tasks t ON t.id = pb.task_id
        WHERE t.owner_id = ?
        ORDER BY pb.day, pb.start_min
        """,
        [current_user_id()],
    )
    return jsonify(rows)


@app.route("/planning", methods=["POST"])
def create_planning_block():
    data = request.get_json() or {}
    task_id = data.get("task_id")
    task = require_owned_task(task_id) if task_id is not None else None
    if task is None:
        return {"error": "Task non trovato"}, 404
    if task["children_count"] > 0:
        return {"error": "La pianificazione è disponibile solo sulle foglie"}, 409

    try:
        day = validate_date(data.get("day"), "Giorno")
        if not day:
            raise ValueError("Giorno mancante")
        start_min = validate_minutes(data.get("start_min"), "Inizio")
        end_min = validate_minutes(data.get("end_min"), "Fine")
        if end_min <= start_min:
            raise ValueError("La fine deve essere successiva all'inizio")
    except ValueError as e:
        return {"error": str(e)}, 400

    new_id = execute_db(
        "INSERT INTO planning_blocks (task_id, day, start_min, end_min) VALUES (?, ?, ?, ?)",
        (task_id, day, start_min, end_min),
    )
    block = query_one("SELECT * FROM planning_blocks WHERE id = ?", [new_id])
    return jsonify(block), 201


@app.route("/planning/<int:block_id>", methods=["PUT"])
def update_planning_block(block_id):
    block = get_owned_planning_block(block_id)
    if block is None:
        return {"error": "Blocco non trovato"}, 404

    data = request.get_json() or {}
    fields = {}
    try:
        if "day" in data:
            day = validate_date(data["day"], "Giorno")
            if not day:
                raise ValueError("Giorno mancante")
            fields["day"] = day
        if "start_min" in data:
            fields["start_min"] = validate_minutes(data["start_min"], "Inizio")
        if "end_min" in data:
            fields["end_min"] = validate_minutes(data["end_min"], "Fine")

        start_min = fields.get("start_min", block["start_min"])
        end_min = fields.get("end_min", block["end_min"])
        if end_min <= start_min:
            raise ValueError("La fine deve essere successiva all'inizio")
    except ValueError as e:
        return {"error": str(e)}, 400

    if not fields:
        return {"error": "Nessun campo da aggiornare"}, 400

    set_clause = ", ".join(f"{key} = ?" for key in fields)
    execute_db(f"UPDATE planning_blocks SET {set_clause} WHERE id = ?", (*fields.values(), block_id))
    return {"status": "ok"}


@app.route("/planning/<int:block_id>", methods=["DELETE"])
def delete_planning_block(block_id):
    if get_owned_planning_block(block_id) is None:
        return {"error": "Blocco non trovato"}, 404
    execute_db("DELETE FROM planning_blocks WHERE id = ?", (block_id,))
    return "", 204


if __name__ == "__main__":
    app.run(debug=True)
