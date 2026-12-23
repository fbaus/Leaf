"""Migrazione non distruttiva per il centro notifiche: crea la tabella notifications.

Aggiunge soltanto (tabella nuova, indici): la versione precedente del codice continua a
funzionare sul DB migrato. Rieseguibile senza errori, non interattiva.
"""

import sqlite3

from config import DB_PATH


def main():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'notifications'")
    existed = cursor.fetchone() is not None
    # stessa definizione di init_db.py
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS notifications (
          id            INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id       INTEGER NOT NULL REFERENCES users(id),
          sender_id     INTEGER NOT NULL REFERENCES users(id),
          type          TEXT NOT NULL,
          task_id       INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
          task_title    TEXT NOT NULL,
          project_title TEXT NOT NULL,
          is_read       INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0,1)),
          created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
        """
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_notifications_task ON notifications(task_id)")
    print("Tabella notifications già presente." if existed else "Tabella notifications creata.")

    conn.commit()
    conn.close()
    print("Migrazione completata.")


if __name__ == "__main__":
    main()
