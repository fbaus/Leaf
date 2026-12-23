"""Migrazione non distruttiva per il centro notifiche: crea la tabella notifications.

Aggiunge soltanto (tabella nuova, indici, avvisi di annullamento ancora da leggere): la versione precedente del codice continua a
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
          old_value     TEXT,
          created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
        """
    )
    # colonna arrivata dopo la prima versione della tabella
    if "old_value" not in [r[1] for r in cursor.execute("PRAGMA table_info(notifications)")]:
        cursor.execute("ALTER TABLE notifications ADD COLUMN old_value TEXT")
        print("Colonna notifications.old_value aggiunta.")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_notifications_task ON notifications(task_id)")
    print("Tabella notifications già presente." if existed else "Tabella notifications creata.")

    # deleghe annullate dal committente e non ancora lette dall'ex esecutore: prima le
    # segnalava il 🔔 sul task, che non c'è più. Solo se manca già la notifica
    cursor.execute(
        """
        WITH RECURSIVE up(task_id, id, parent_id, title) AS (
            SELECT id, id, parent_id, title FROM tasks WHERE cancel_notice_from IS NOT NULL
            UNION
            SELECT up.task_id, t.id, t.parent_id, t.title FROM tasks t JOIN up ON t.id = up.parent_id
        )
        INSERT INTO notifications (user_id, sender_id, type, task_id, task_title, project_title)
        SELECT t.owner_id, t.cancel_notice_from, 'delega_annullata', t.id, t.title, up.title
        FROM tasks t JOIN up ON up.task_id = t.id AND up.parent_id IS NULL
        WHERE NOT EXISTS (
            SELECT 1 FROM notifications n WHERE n.task_id = t.id AND n.type = 'delega_annullata'
        )
        """
    )
    # changes() e non rowcount, che con WITH ... INSERT vale sempre -1
    recovered = cursor.execute("SELECT changes()").fetchone()[0]
    print(f"Deleghe annullate non ancora lette riportate nel centro notifiche: {recovered}.")

    conn.commit()
    conn.close()
    print("Migrazione completata.")


if __name__ == "__main__":
    main()
