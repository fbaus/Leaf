"""Migrazione non distruttiva da Note a Messaggi: crea la tabella messages e vi copia le note
esistenti, una riga per ogni messaggio.

Nella tabella notes c'è una riga per giorno, con dentro più messaggi (dal più recente),
ognuno preceduto da un timbro "[gg/mm/aaaa hh:mm:ss utente] "; i più vecchi hanno solo
"[hh:mm] ", o niente. Qui vengono separati. I testi senza timbro prendono solo il giorno
della nota; quelli senza utente sono attribuiti al proprietario del task (al committente, se
è delegato).

La tabella notes resta com'è: la versione precedente del codice continua a funzionare sul DB
migrato. Rieseguibile senza errori, non interattiva: copia solo ciò che manca, comprese le
note scritte dalla versione precedente dopo un eventuale ritorno indietro.
"""

import re
import sqlite3
from collections import Counter
from datetime import datetime

from config import DB_PATH

STAMP = re.compile(r"^\[((?:\d{2}/\d{2}/\d{4} )?\d{2}:\d{2}(?::\d{2})?)(?: ([^\]\n]{1,30}))?\] ?", re.M)


def parse_stamp(value, note_date):
    if "/" not in value:
        value = f"{note_date[8:10]}/{note_date[5:7]}/{note_date[:4]} {value}"
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass
    return None


def split_note(note_date, text):
    """[(data, nome utente o None, testo)] dal più vecchio al più recente."""
    text = text.replace("\r\n", "\n")
    stamps = [m for m in STAMP.finditer(text) if parse_stamp(m.group(1), note_date)]
    pieces = []
    head = text[: stamps[0].start()] if stamps else text
    if head.strip():
        pieces.append((note_date, None, head.strip()))
    for i, m in enumerate(stamps):
        end = stamps[i + 1].start() if i + 1 < len(stamps) else len(text)
        body = text[m.end():end].strip()
        if body:
            pieces.append((parse_stamp(m.group(1), note_date), m.group(2), body))
    # a parità di orario il più vecchio è quello più in basso nella nota
    return sorted(pieces[::-1], key=lambda piece: piece[0])


def main():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'messages'")
    existed = cursor.fetchone() is not None
    # stessa definizione di init_db.py
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
          id              INTEGER PRIMARY KEY AUTOINCREMENT,
          task_id         INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          author_id       INTEGER REFERENCES users(id),
          author_name     TEXT,
          text            TEXT NOT NULL,
          created_at      TEXT NOT NULL DEFAULT (datetime('now','localtime')),
          edited_at       TEXT,
          deleted_at      TEXT,
          reply_to_id     INTEGER REFERENCES messages(id) ON DELETE SET NULL,
          forwarded_from  TEXT,
          source_note_id  INTEGER
        )
        """
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_id, created_at)")
    print("Tabella messages già presente." if existed else "Tabella messages creata.")

    users = {name.lower(): uid for uid, name in cursor.execute("SELECT id, username FROM users")}
    # un messaggio modificato o eliminato conserva nota di origine e data: così si riconosce
    already = Counter(
        cursor.execute("SELECT source_note_id, created_at FROM messages WHERE source_note_id IS NOT NULL")
    )
    notes = cursor.execute(
        """
        SELECT n.id, n.task_id, n.note_date, n.text, COALESCE(t.committente_user_id, t.owner_id)
        FROM notes n JOIN tasks t ON t.id = n.task_id
        ORDER BY n.note_date, n.id
        """
    ).fetchall()
    copied = 0
    for note_id, task_id, note_date, text, default_author in notes:
        for created_at, name, body in split_note(note_date, text):
            if already[(note_id, created_at)] > 0:
                already[(note_id, created_at)] -= 1
                continue
            # un nome che non corrisponde più a nessun utente resta come testo
            author_id = users.get(name.lower()) if name else default_author
            cursor.execute(
                "INSERT INTO messages (task_id, author_id, author_name, text, created_at, source_note_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, author_id, name if author_id is None else None, body, created_at, note_id),
            )
            copied += 1
    print(f"Messaggi copiati dalle note: {copied}.")

    conn.commit()
    conn.close()
    print("Migrazione completata.")


if __name__ == "__main__":
    main()
