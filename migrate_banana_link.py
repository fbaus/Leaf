"""Migrazione non distruttiva per le banane collegate a un task:
- tasks.executor_parent_id: posizione di una banana "agganciata" (lanciata da un nodo del
  committente, o accettata come banana da una delega normale) nell'albero dell'ESECUTORE.
  parent_id resta la posizione nell'albero del committente; NULL = per l'esecutore è una
  radice (come prima di questa migrazione);
- tasks.cancel_notice_from: avviso per l'esecutore "il committente X ha annullato la
  delega/banana", azzerato quando l'esecutore lo legge.

Aggiunge soltanto due colonne che nascono NULL su tutti i task: la versione precedente del
codice continua a funzionare sul DB migrato. Rieseguibile senza errori (idempotente).
"""

import sqlite3

from config import DB_PATH


def column_exists(cursor, table, column):
    cursor.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cursor.fetchall())


def main():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    if not column_exists(cursor, "tasks", "executor_parent_id"):
        cursor.execute(
            "ALTER TABLE tasks ADD COLUMN executor_parent_id INTEGER "
            "REFERENCES tasks(id) ON DELETE SET NULL"
        )
        print("Colonna tasks.executor_parent_id aggiunta.")
    else:
        print("Colonna tasks.executor_parent_id già presente.")

    if not column_exists(cursor, "tasks", "cancel_notice_from"):
        cursor.execute("ALTER TABLE tasks ADD COLUMN cancel_notice_from INTEGER REFERENCES users(id)")
        print("Colonna tasks.cancel_notice_from aggiunta.")
    else:
        print("Colonna tasks.cancel_notice_from già presente.")

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_tasks_executor_parent_id ON tasks(executor_parent_id) "
        "WHERE executor_parent_id IS NOT NULL"
    )

    conn.commit()
    conn.close()
    print("Migrazione completata.")


if __name__ == "__main__":
    main()
