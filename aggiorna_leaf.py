"""Aggiornamento di Leaf sul server di produzione (servizio Windows "Leaf", NSSM).

Uso, da PowerShell COME AMMINISTRATORE nella cartella C:\\Leaf:

    .\\venv\\Scripts\\python.exe aggiorna_leaf.py            aggiorna se ci sono novità
    .\\venv\\Scripts\\python.exe aggiorna_leaf.py --forza    rifà migrazioni e riavvio
                                                           anche senza novità

Passi: controllo modifiche locali → git fetch → backup del DB → git merge --ff-only →
stop servizio → tutte le migrazioni → collaudo del codice nuovo sul DB vero (in sola
lettura) → start servizio → verifica HTTP.

Se migrazioni o collaudo falliscono, il codice torna alla versione precedente e il
servizio riparte con quella: Leaf resta utilizzabile e lo script mostra l'errore.
Le migrazioni aggiungono solo colonne/indici, quindi la versione vecchia funziona
anche sul DB già migrato.
"""

import ctypes
import glob
import os
import re
import subprocess
import sys
import time
import urllib.request

SERVICE = "Leaf"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HEALTH_URL = "http://127.0.0.1:8000/"
# migrazioni da NON lanciare in automatico (interattive o una tantum)
MIGRAZIONI_ESCLUSE = {"migrate_users.py"}

# collaudo: carica il codice appena scaricato in un processo nuovo e chiama, per ogni
# utente, le route GET principali sul DB vero. Sono route di sola lettura. Un errore
# di schema (migrazione mancante) qui fa fallire il collaudo PRIMA di riaprire Leaf.
COLLAUDO = r"""
import sqlite3
from app import app
from config import DB_PATH
app.config["PROPAGATE_EXCEPTIONS"] = True
conn = sqlite3.connect(DB_PATH)
user_ids = [row[0] for row in conn.execute("SELECT id FROM users")]
conn.close()
client = app.test_client()
for uid in user_ids:
    with client.session_transaction() as s:
        s["user_id"] = uid
    for path in ("/me", "/tasks", "/workload", "/notifications"):
        r = client.get(path)
        if r.status_code != 200:
            raise SystemExit(f"{path} per l'utente {uid}: HTTP {r.status_code}")
print(f"collaudo ok ({len(user_ids)} utenti)")
"""


class Errore(Exception):
    pass


def titolo(testo):
    print(f"\n=== {testo}")


# i processi figli (python) scrivono in UTF-8, qualunque sia la console
ENV_FIGLI = {**os.environ, "PYTHONIOENCODING": "utf-8"}


def esegui(cmd, controlla=True, silenzioso=False):
    r = subprocess.run(cmd, cwd=BASE_DIR, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV_FIGLI)
    uscita = (r.stdout + r.stderr).strip()
    if uscita and (not silenzioso or r.returncode != 0):
        print("   " + uscita.replace("\n", "\n   "))
    if controlla and r.returncode != 0:
        raise Errore(f"comando fallito: {' '.join(cmd)}")
    return r


def git(*args, controlla=True, silenzioso=False):
    return esegui(["git", *args], controlla=controlla, silenzioso=silenzioso)


def versione_leaf():
    """Numero di versione del codice ora su disco. Si legge il file invece di importarlo:
    cambia durante l'aggiornamento, e nelle versioni più vecchie non esiste."""
    try:
        with open(os.path.join(BASE_DIR, "version.py"), encoding="utf-8") as f:
            trovata = re.search(r'^VERSION = "(.+)"', f.read(), re.MULTILINE)
    except OSError:
        trovata = None
    return trovata.group(1) if trovata else "non numerata"


def servizio(azione):
    esegui(["powershell", "-NoProfile", "-Command", f"{azione}-Service {SERVICE}"])


def stato_servizio():
    r = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-Service {SERVICE}).Status"],
                       capture_output=True, text=True)
    return r.stdout.strip()


def migrazioni_e_collaudo():
    titolo("Migrazioni del database")
    for path in sorted(glob.glob(os.path.join(BASE_DIR, "migrate_*.py"))):
        nome = os.path.basename(path)
        if nome in MIGRAZIONI_ESCLUSE:
            continue
        print(f" - {nome}")
        esegui([sys.executable, nome])
    titolo("Collaudo del codice sul database")
    esegui([sys.executable, "-c", COLLAUDO])


def attendi_http():
    for _ in range(30):
        try:
            with urllib.request.urlopen(HEALTH_URL, timeout=2) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(1)
    return False


def main():
    sys.stdout.reconfigure(errors="replace")
    forza = "--forza" in sys.argv[1:]
    if os.name == "nt" and not ctypes.windll.shell32.IsUserAnAdmin():
        raise Errore("serve PowerShell aperta COME AMMINISTRATORE (per fermare/avviare il servizio).")

    titolo("Controllo modifiche locali")
    if git("status", "--porcelain", "--untracked-files=no", silenzioso=True).stdout.strip():
        raise Errore("ci sono file modificati sul server: nessuna azione eseguita. Chiedere prima di procedere.")
    print("   nessuna")

    titolo("Controllo aggiornamenti")
    git("fetch")
    nuovi = int(git("rev-list", "--count", "HEAD..@{u}", silenzioso=True).stdout.strip() or 0)
    if nuovi == 0 and not forza:
        print("   Leaf è già aggiornato, nulla da fare.")
        print("   (Usa --forza per rifare comunque migrazioni e riavvio.)")
        return
    if nuovi:
        print(f"   {nuovi} aggiornamenti da installare:")
        git("log", "--oneline", "HEAD..@{u}")

    titolo("Backup del database")
    esegui([sys.executable, "backup_db.py"])

    versione_precedente = git("rev-parse", "HEAD", silenzioso=True).stdout.strip()
    numero_precedente = versione_leaf()
    if nuovi:
        titolo("Scarico gli aggiornamenti")
        git("merge", "--ff-only", "@{u}")
        print(f"   versione di Leaf: {numero_precedente} -> {versione_leaf()}")

    titolo(f"Fermo il servizio {SERVICE}")
    servizio("Stop")

    try:
        migrazioni_e_collaudo()
    except Errore:
        print("\n!!! MIGRAZIONI O COLLAUDO FALLITI: torno alla versione precedente del codice.")
        if nuovi:
            git("reset", "--hard", versione_precedente)
        titolo(f"Riavvio il servizio {SERVICE} con la versione precedente")
        servizio("Start")
        print(f"   servizio: {stato_servizio()}, sito: {'OK' if attendi_http() else 'NON RISPONDE'}")
        raise Errore("aggiornamento NON installato. Leggere l'errore sopra (e girarlo a chi sviluppa Leaf).")

    titolo(f"Avvio il servizio {SERVICE}")
    servizio("Start")
    if not attendi_http():
        raise Errore(f"il servizio è {stato_servizio()} ma il sito non risponde su {HEALTH_URL}.")

    titolo("FATTO")
    git("log", "--oneline", "-1")
    print(f"   Leaf {versione_leaf()} è aggiornato e in funzione.")


if __name__ == "__main__":
    try:
        main()
    except Errore as e:
        print(f"\nERRORE: {e}")
        sys.exit(1)
