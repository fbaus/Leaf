"""Migrazione non distruttiva per le scritture via connettore Claude (MCP):
- users.api_token_can_write: 0/1, se il token dell'utente può anche scrivere tramite
  /mcp (default 0: sola lettura; si abilita con manage_users.py grant-token-write);
- tabella mcp_audit_log: registro di ogni scrittura tentata tramite Claude.

Aggiunge soltanto (colonna con default, tabella nuova, indice): la versione precedente
del codice continua a funzionare sul DB migrato. Rieseguibile senza errori.
"""

import sqlite3

from config import DB_PATH


def column_exists(cursor, table, column):
    cursor.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cursor.fetchall())


def main():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    if not column_exists(cursor, "users", "api_token_can_write"):
        cursor.execute(
            "ALTER TABLE users ADD COLUMN api_token_can_write INTEGER NOT NULL DEFAULT 0 "
            "CHECK (api_token_can_write IN (0,1))"
        )
        print("Colonna users.api_token_can_write aggiunta.")
    else:
        print("Colonna users.api_token_can_write già presente.")

    cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'mcp_audit_log'")
    existed = cursor.fetchone() is not None
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS mcp_audit_log (
          id          INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id     INTEGER NOT NULL REFERENCES users(id),
          tool        TEXT NOT NULL,
          arguments   TEXT NOT NULL,
          outcome     TEXT NOT NULL,
          task_id     INTEGER,
          created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
        """
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_mcp_audit_log_user ON mcp_audit_log(user_id, created_at)")
    print("Tabella mcp_audit_log già presente." if existed else "Tabella mcp_audit_log creata.")

    conn.commit()
    conn.close()
    print("Migrazione completata.")


if __name__ == "__main__":
    main()
