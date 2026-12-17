"""Migrazione non distruttiva del database live: porta il limite di tasks.description da
300 a 1000 caratteri (vincolo CHECK nella definizione della tabella).

SQLite non permette di modificare un CHECK con ALTER TABLE, e ricostruire `tasks`
(rename → create → copy → drop) è proprio l'operazione che in passato ha rotto le FK di
`notes` (vedi CLAUDE.md, gotcha su ALTER TABLE ... RENAME TO). Si usa invece la procedura
documentata da SQLite per i cambi di schema che non toccano il formato su disco
(https://www.sqlite.org/lang_altertable.html, "Making Other Kinds Of Table Schema
Changes"): si riscrive il testo del CHECK in sqlite_master con PRAGMA writable_schema,
dentro una transazione, incrementando schema_version. Allentare un CHECK è sicuro: tutti i
dati esistenti (<= 300) rispettano il nuovo limite. Nessun dato viene toccato.

Rieseguibile senza errori (idempotente), non interattiva. La versione precedente del
codice continua a funzionare sul DB migrato (valida comunque a 300 lato applicazione).
"""

import re
import sqlite3

from config import DB_PATH

OLD_CHECK = re.compile(r"length\(description\)\s*<=\s*300\b")
NEW_CHECK = "length(description) <= 1000"


def main():
    conn = sqlite3.connect(DB_PATH, isolation_level=None)  # transazioni gestite a mano
    cursor = conn.cursor()

    sql = cursor.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'"
    ).fetchone()[0]

    if NEW_CHECK in sql:
        print("Limite descrizione a 1000 caratteri già presente.")
    elif not OLD_CHECK.search(sql):
        raise SystemExit(
            "ERRORE: vincolo sulla descrizione non riconosciuto nello schema di tasks, "
            "nessuna modifica fatta."
        )
    else:
        new_sql = OLD_CHECK.sub(NEW_CHECK, sql, count=1)
        cursor.execute("BEGIN IMMEDIATE")
        try:
            version = cursor.execute("PRAGMA schema_version").fetchone()[0]
            cursor.execute("PRAGMA writable_schema = ON")
            cursor.execute(
                "UPDATE sqlite_master SET sql = ? WHERE type = 'table' AND name = 'tasks'",
                (new_sql,),
            )
            cursor.execute(f"PRAGMA schema_version = {version + 1}")
            cursor.execute("PRAGMA writable_schema = OFF")
            cursor.execute("COMMIT")
        except Exception:
            cursor.execute("ROLLBACK")
            raise
        conn.close()

        # riapre la connessione per rileggere lo schema da zero e verificarlo
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        result = cursor.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise SystemExit(f"ERRORE: integrity_check dopo la migrazione: {result}")
        print("Limite descrizione portato a 1000 caratteri.")

    conn.close()
    print("Migrazione completata.")


if __name__ == "__main__":
    main()
