import sqlite3

from config import DB_PATH

conn = sqlite3.connect(DB_PATH)
cursor = conn.cursor()

cursor.executescript("""
DROP TABLE IF EXISTS notifications;
DROP TABLE IF EXISTS mcp_audit_log;
DROP TABLE IF EXISTS messages;
DROP TABLE IF EXISTS notes;
DROP TABLE IF EXISTS task_dependencies;
DROP TABLE IF EXISTS tasks;
DROP TABLE IF EXISTS users;

CREATE TABLE users (
  id                     INTEGER PRIMARY KEY AUTOINCREMENT,
  username               TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(username) BETWEEN 1 AND 30),
  password_hash          TEXT NOT NULL,
  is_superuser           INTEGER NOT NULL DEFAULT 0 CHECK (is_superuser IN (0,1)),
  can_set_project_code   INTEGER NOT NULL DEFAULT 0 CHECK (can_set_project_code IN (0,1)),
  -- SHA-256 del token API personale (connettore MCP per Claude): mai il token in chiaro
  api_token_hash         TEXT,
  -- 1 = il token può anche scrivere tramite /mcp (connettore Claude); default sola lettura
  api_token_can_write    INTEGER NOT NULL DEFAULT 0 CHECK (api_token_can_write IN (0,1)),
  created_at            TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE tasks (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  parent_id       INTEGER REFERENCES tasks(id) ON DELETE CASCADE,
  owner_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  title           TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 60),
  description     TEXT CHECK (description IS NULL OR length(description) <= 1000),
  deadline        TEXT,
  status          INTEGER CHECK (status IS NULL OR status BETWEEN 1 AND 10),
  label           TEXT CHECK (label IS NULL OR label IN ('APERTO', 'CHIUSO')),
  assegnato       TEXT CHECK (assegnato IS NULL OR length(assegnato) <= 20),
  -- non più usata (avviso 📅 rimosso), tenuta per compatibilità con i DB esistenti
  escalation_seen INTEGER NOT NULL DEFAULT 0 CHECK (escalation_seen IN (0, 1)),
  focus           INTEGER NOT NULL DEFAULT 0 CHECK (focus IN (0,1)),
  urgent          INTEGER NOT NULL DEFAULT 0 CHECK (urgent IN (0,1)),
  execution_date  TEXT,
  estimated_days  REAL CHECK (estimated_days IS NULL OR estimated_days > 0),
  -- solo un nodo radice (parent_id NULL) può avere un codice progetto: i discendenti lo
  -- ereditano per calcolo (risalendo la radice), mai copiato/memorizzato su di loro
  project_code    TEXT CHECK (project_code IS NULL OR (parent_id IS NULL AND project_code GLOB '[0-9][0-9][0-9]-20[0-9][0-9]')),
  -- delega interna fra utenti registrati: committente/esecutore valorizzati solo sul nodo
  -- effettivamente delegato, mai ereditati dai discendenti (a differenza di project_code)
  committente_user_id INTEGER REFERENCES users(id),
  executor_user_id    INTEGER REFERENCES users(id),
  -- canale "ticket": valorizzato una volta sola alla creazione (mai più toccato da delega/
  -- accettazione/rifiuto/completamento), a differenza di committente_user_id che segue la
  -- delega attiva e torna NULL se il ticket viene rifiutato/interrotto. Serve a ricordare
  -- "di chi è questo ticket" anche quando non è delegato a nessuno (rifiutato, da rinviare),
  -- così la vista Ticket e l'esclusione dall'Albero restano stabili in ogni stato — vedi
  -- isTicketOfMine in utils.js
  ticket_owner_id INTEGER REFERENCES users(id),
  -- banana "agganciata" (lanciata da un nodo del committente, o delega normale accettata
  -- come banana): parent_id resta la sua posizione nell'albero del COMMITTENTE, questa è la
  -- posizione che l'esecutore le ha dato nel proprio albero (NULL = per lui è una radice).
  -- Vedi effective_parent_id in app.py. Banane solitarie e deleghe normali: sempre NULL
  executor_parent_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  -- avviso per l'esecutore: il committente (questo utente) ha annullato la delega e il task
  -- è diventato un'attività sua personale — azzerato quando l'esecutore lo legge
  cancel_notice_from INTEGER REFERENCES users(id),
  delegation_status TEXT CHECK (delegation_status IS NULL OR delegation_status IN ('in_attesa','accettata')),
  -- non più scritta (sostituita dalla tabella notifications), tenuta per compatibilità
  delegation_notice TEXT CHECK (delegation_notice IS NULL OR delegation_notice IN ('posticipata','anticipata','accettata')),
  -- foglia delegata chiusa come COMPLETATO in attesa di conferma del committente (fase di
  -- "accettazione del completamento", analoga a delegation_status='in_attesa' per la delega
  -- stessa): delegation_status resta 'accettata' per tutta questa fase, è questo flag a
  -- marcare l'attesa, non un nuovo valore del suo enum (vedi CHECK sotto e gotcha CHECK
  -- incrociati in CLAUDE.md)
  completion_pending INTEGER NOT NULL DEFAULT 0 CHECK (completion_pending IN (0,1)),
  -- ultima decisione del committente su un task delegato che l'esecutore ha scomposto in
  -- figli (sempre NULL su una foglia, che si riapre davvero): decade appena il ramo non
  -- risulta più completato, vedi branch_completion_statements in app.py
  completion_decision TEXT CHECK (completion_decision IS NULL OR completion_decision IN ('confermato','rifiutato')),
  -- un ramo può essere marcato "chiuso" senza chiudere i figli (restano APERTO, invariati):
  -- serve solo a nascondere il sottoalbero dalla vista Foglie finché non si riapre il ramo
  -- (reversibile). Colonna indipendente da `status`/`label` (che restano sempre NULL su un
  -- ramo, mai riusati per questo) apposta: moltissimo codice assume che label/status siano
  -- presenti solo su una foglia — sovrascriverli su un ramo avrebbe rischiato di rompere
  -- silenziosamente quel presupposto altrove (calcolo status APERTO, badge, filtri...)
  -- mai 9/COMPLETATO: chiudere un ramo dall'alto è una sospensione (Quarantena/Interrotto),
  -- non una dichiarazione di completamento — le foglie vere restano APERTO
  branch_closed_status INTEGER CHECK (branch_closed_status IS NULL OR branch_closed_status IN (8, 10)),
  created_at      TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  -- colonne, non CHECK, devono precedere questi vincoli a livello di tabella (grammatica SQLite)
  CHECK (
    (committente_user_id IS NULL AND executor_user_id IS NULL AND delegation_status IS NULL)
    OR (committente_user_id IS NOT NULL AND executor_user_id IS NOT NULL AND delegation_status IS NOT NULL)
  ),
  CHECK (delegation_notice IS NULL OR committente_user_id IS NOT NULL),
  CHECK (completion_pending = 0 OR executor_user_id IS NOT NULL)
);

CREATE INDEX idx_tasks_parent_id ON tasks(parent_id);
CREATE INDEX idx_tasks_owner_id ON tasks(owner_id);
-- un solo task in focus PER UTENTE, non uno globale in tutta l'app: senza owner_id
-- nella chiave, attivare il focus di un utente spegnerebbe quello di un altro
CREATE UNIQUE INDEX idx_tasks_focus_unique ON tasks(owner_id) WHERE focus = 1;
-- codice progetto unico in tutta l'app (fra tutti gli utenti, non solo per owner): è
-- proprio la segnalazione della collisione fra utenti diversi il punto della funzionalità
CREATE UNIQUE INDEX idx_tasks_project_code ON tasks(project_code) WHERE project_code IS NOT NULL;
CREATE INDEX idx_tasks_committente_user_id ON tasks(committente_user_id) WHERE committente_user_id IS NOT NULL;
CREATE INDEX idx_tasks_executor_user_id ON tasks(executor_user_id) WHERE executor_user_id IS NOT NULL;
CREATE INDEX idx_tasks_ticket_owner_id ON tasks(ticket_owner_id) WHERE ticket_owner_id IS NOT NULL;
CREATE INDEX idx_tasks_executor_parent_id ON tasks(executor_parent_id) WHERE executor_parent_id IS NOT NULL;

CREATE TABLE task_dependencies (
  task_id       INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  depends_on_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  PRIMARY KEY (task_id, depends_on_id),
  CHECK (task_id != depends_on_id)
);

-- non più usata (sostituita da messages), tenuta per compatibilità con i DB esistenti e
-- perché migrate_messages.py la legge
CREATE TABLE notes (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  note_date   TEXT NOT NULL,
  text        TEXT NOT NULL,
  updated_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE UNIQUE INDEX idx_notes_task_day ON notes(task_id, note_date);

CREATE TABLE messages (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id         INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  author_id       INTEGER REFERENCES users(id),
  author_name     TEXT, -- solo per note importate di un utente che non esiste più
  text            TEXT NOT NULL, -- svuotato quando il messaggio viene eliminato
  -- solo il giorno, senza ora, per le note più vecchie che non la riportavano
  created_at      TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  edited_at       TEXT,
  deleted_at      TEXT,
  reply_to_id     INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  forwarded_from  TEXT, -- nome dell'autore originale di un messaggio inoltrato
  source_note_id  INTEGER -- nota da cui è stato importato (migrate_messages.py)
);
CREATE INDEX idx_messages_task ON messages(task_id, created_at);

DROP TABLE IF EXISTS checklist_items;

CREATE TABLE checklist_items (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id         INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  description     TEXT NOT NULL CHECK (length(description) BETWEEN 1 AND 60),
  assegnato       TEXT CHECK (assegnato IS NULL OR length(assegnato) <= 20),
  execution_date  TEXT,
  deadline        TEXT,
  completed       INTEGER NOT NULL DEFAULT 0 CHECK (completed IN (0,1)),
  created_at      TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_checklist_task_id ON checklist_items(task_id);

DROP TABLE IF EXISTS planning_blocks;

CREATE TABLE planning_blocks (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  day         TEXT NOT NULL,
  start_min   INTEGER NOT NULL CHECK (start_min >= 0 AND start_min < 1440),
  end_min     INTEGER NOT NULL CHECK (end_min > 0 AND end_min <= 1440),
  created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  CHECK (end_min > start_min)
);
CREATE INDEX idx_planning_blocks_day ON planning_blocks(day);
CREATE INDEX idx_planning_blocks_task_id ON planning_blocks(task_id);

-- registro delle scritture fatte tramite il connettore Claude (/mcp). task_id è un
-- semplice intero, non una FK: il registro deve sopravvivere alla cancellazione del task
CREATE TABLE mcp_audit_log (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id     INTEGER NOT NULL REFERENCES users(id),
  tool        TEXT NOT NULL,
  arguments   TEXT NOT NULL,
  outcome     TEXT NOT NULL,
  task_id     INTEGER,
  created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_mcp_audit_log_user ON mcp_audit_log(user_id, created_at);

-- centro notifiche: una riga per destinatario (user_id). task_title/project_title sono copie
-- al momento dell'evento, così lo storico resta leggibile se il task cambia o sparisce.
-- `type` senza CHECK: i valori ammessi sono in NOTIFICATION_MESSAGES (app.py), aggiungerne
-- uno non deve richiedere una migrazione
CREATE TABLE notifications (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id       INTEGER NOT NULL REFERENCES users(id),
  sender_id     INTEGER NOT NULL REFERENCES users(id),
  type          TEXT NOT NULL,
  task_id       INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  task_title    TEXT NOT NULL,
  project_title TEXT NOT NULL,
  is_read       INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0,1)),
  old_value     TEXT, -- deadline di partenza, per gli avvisi di deadline spostata
  created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_notifications_user ON notifications(user_id, id);
CREATE INDEX idx_notifications_task ON notifications(task_id);
""")

conn.commit()
conn.close()

print("Database ricreato correttamente.")
