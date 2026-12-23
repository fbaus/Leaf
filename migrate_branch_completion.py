"""Migrazione non distruttiva per la conferma del completamento dei task delegati che
l'esecutore ha scomposto in sotto-attività: aggiunge tasks.completion_decision (la decisione
del committente sul ramo: 'confermato' o 'rifiutato').

Aggiunge soltanto una colonna che nasce NULL: la versione precedente del codice continua a
funzionare sul DB migrato. Rieseguibile senza errori, non interattiva.
"""

import sqlite3

from config import DB_PATH


def main():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    if "completion_decision" not in [r[1] for r in cursor.execute("PRAGMA table_info(tasks)")]:
        # stessa definizione di init_db.py
        cursor.execute(
            "ALTER TABLE tasks ADD COLUMN completion_decision TEXT CHECK "
            "(completion_decision IS NULL OR completion_decision IN ('confermato','rifiutato'))"
        )
        print("Colonna tasks.completion_decision aggiunta.")
    else:
        print("Colonna tasks.completion_decision già presente.")
    conn.commit()
    conn.close()
    print("Migrazione completata.")


if __name__ == "__main__":
    main()
