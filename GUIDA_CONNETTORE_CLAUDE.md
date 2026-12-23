# Interrogare Leaf con Claude Desktop

Con il connettore Leaf puoi fare a Claude domande sui tuoi task in linguaggio naturale, ad esempio *"cosa ho in scadenza questa settimana?"* o *"riassumi lo stato del progetto 034-2024"*, senza aprire Leaf.

## Cosa fa (e cosa non fa)

- **Lettura**: Claude può leggere i tuoi task, i messaggi, le checklist e il carico di lavoro.
- **Creazione e modifica, solo se abilitate**: se l'amministratore ha abilitato la scrittura per il tuo utente, Claude può anche **creare** nuovi nodi e **modificare** i parametri dei tuoi task come faresti tu dalla finestra di configurazione: titolo, descrizione, date, stima, assegnatario, codice progetto, dipendenze, apertura/chiusura e focus. **Non può cancellare né spostare** nodi, né gestire le deleghe: quello si fa solo da Leaf nel browser. Senza abilitazione il connettore è in sola lettura e il server Leaf rifiuta qualunque scrittura.
- **Vede solo i tuoi dati**, gli stessi che vedi tu accedendo a Leaf dal browser (i tuoi task e quelli che hai delegato). Non vede l'albero degli altri colleghi.
- **Funziona solo in rete aziendale** (o in VPN): il connettore parla direttamente con il server Leaf, che non è raggiungibile da internet.

## Cosa ti serve

1. **Claude Desktop** installato e con il tuo account attivo.
2. **Il tuo token personale**, che ti dà l'amministratore di Leaf. Assomiglia a `leaf_Ab3...` ed è **come una password**: non condividerlo e non scriverlo in chat o nelle email.
3. Il file **`leaf.mcpb`** (te lo dà l'amministratore, oppure lo trovi nella cartella `leaf_mcp` del progetto Leaf).

Non serve installare Python né altro: l'estensione usa il motore già incluso in Claude Desktop.

## Installazione (2 minuti, una sola volta)

1. Salva `leaf.mcpb` in una cartella del tuo PC (es. *Documenti*).
2. In Claude Desktop apri **Impostazioni → Estensioni → Impostazioni avanzate** e, nella sezione per sviluppatori, clicca **Installa estensione…**; scegli il file `leaf.mcpb`.
   *Non fare doppio clic sul file e non trascinarlo nella finestra: con Claude Desktop installato dal Microsoft Store non funziona (al doppio clic si apre un terminale vuoto).*
3. Clicca **Installa** e compila le due impostazioni richieste:
   - **Indirizzo di Leaf**: lascia quello proposto (`http://192.168.13.114:8000`) salvo indicazioni diverse;
   - **Token personale**: incolla il tuo token. Claude Desktop lo conserva cifrato in *Gestione credenziali* di Windows.
4. **Attiva l'estensione a mano**: in **Impostazioni → Estensioni** accendi l'interruttore sulla riga *Leaf*. Claude Desktop non la attiva da solo, e finché è spenta Claude risponde che non esiste nessun connettore Leaf.

Se in *Impostazioni* non vedi la sezione *Estensioni*, o l'installazione è bloccata, probabilmente le estensioni sono disattivate dalle impostazioni aziendali di Claude: chiedi all'amministratore, oppure usa l'installazione manuale qui sotto.

### Verifica

Apri una **nuova** conversazione (quelle già aperte non vedono gli strumenti aggiunti dopo) e scrivi:

> Con quale utente sei connesso a Leaf?

Claude può chiederti il permesso di usare lo strumento Leaf: scegli *Consenti* (o *Consenti sempre*, se non vuoi essere interpellato ogni volta). Se risponde con il tuo nome utente, è tutto pronto.

**Aggiornamenti:** gli strumenti di Leaf si aggiornano sul server, non serve reinstallare nulla; per vedere strumenti nuovi basta spegnere e riaccendere l'estensione (Claude Desktop ne legge l'elenco solo all'avvio). Solo se l'amministratore ti dà un nuovo `leaf.mcpb`, ripeti i passi 1-3 (e controlla che resti attiva).

## Installazione manuale (alternativa, richiede Python)

Usala solo se l'estensione non si può installare.

1. **Python 3.9 o successivo** sul tuo PC. Per controllare, apri PowerShell e scrivi `python --version`. Se non risponde con un numero di versione, installalo da python.org (spunta *"Add python.exe to PATH"* durante l'installazione). Non servono pacchetti aggiuntivi.
2. Il file **`leaf_mcp.py`** (cartella `leaf_mcp` del progetto Leaf).

### A. Copia lo script

Metti `leaf_mcp.py` in una cartella locale del tuo PC, ad esempio `C:\Leaf\leaf_mcp.py`. Il percorso non deve cambiare dopo la configurazione.

### B. Trova il percorso di Python

In PowerShell:

```powershell
(Get-Command python).Source
```

Annota il risultato, ad esempio `C:\Users\mario\AppData\Local\Programs\Python\Python313\python.exe`. Se il percorso contiene `WindowsApps`, è il collegamento del Microsoft Store e a volte non funziona con Claude Desktop: in quel caso installa Python da python.org.

### C. Modifica la configurazione di Claude Desktop

1. In Claude Desktop apri **Impostazioni → Sviluppatore → Modifica configurazione**. Si apre la cartella con il file `claude_desktop_config.json` (di solito in `%APPDATA%\Claude\`).
2. Apri il file con il Blocco note.
3. Aggiungi il blocco `leaf`. Se il file è vuoto o contiene solo `{}`, incolla tutto questo:

```json
{
  "mcpServers": {
    "leaf": {
      "command": "C:\\Users\\mario\\AppData\\Local\\Programs\\Python\\Python313\\python.exe",
      "args": ["C:\\Leaf\\leaf_mcp.py"],
      "env": {
        "LEAF_URL": "http://192.168.13.114:8000",
        "LEAF_TOKEN": "incolla-qui-il-tuo-token"
      }
    }
  }
}
```

Sostituisci:
- `command`: il percorso di Python del passo B;
- `args`: il percorso dove hai messo `leaf_mcp.py`;
- `LEAF_TOKEN`: il tuo token personale.

Attenzione ai dettagli:
- Nei percorsi Windows ogni backslash va **raddoppiato** (`\\`), come nell'esempio.
- Se il file contiene già altri server sotto `"mcpServers"`, **non** incollare tutto: aggiungi solo il blocco `"leaf": { ... }` accanto agli altri, separato da una virgola.
- Se il file contiene già altre impostazioni, aggiungi `"mcpServers"` senza cancellarle.

### D. Riavvia Claude Desktop e verifica

Chiudilo **completamente**, non solo la finestra: clic destro sull'icona nell'area di notifica (vicino all'orologio) e *Esci*, poi riaprilo. Poi fai la verifica descritta sopra.

## Cosa puoi chiedere

Claude sceglie da solo lo strumento giusto. Alcuni esempi:

- *"Cosa ho in scadenza nei prossimi 7 giorni?"*
- *"Quali dei miei task sono scaduti? Ordinali per urgenza."*
- *"Fammi un riepilogo del progetto 034-2024: a che punto siamo e cosa blocca?"*
- *"Cerca tutti i task che parlano di PIC32."*
- *"Cosa ho scritto nei messaggi del task 'Validazione IDC' nell'ultimo mese?"*
- *"Chi ha il carico di lavoro più alto in questo momento?"*
- *"Preparami una bozza di stato avanzamento da mandare al cliente per il progetto S495."*

Dietro le quinte Claude dispone di questi strumenti di lettura: `whoami`, `list_tasks`, `search_tasks`, `get_task`, `get_task_tree`, `get_notes`, `get_workload`.

### Creare e modificare task (se abilitato)

Esempi: *"Crea sotto il progetto S495 un nodo 'Collaudo' con le sotto-attività 'Prova a vuoto' e 'Prova a carico'"*, *"Trasforma questi appunti di riunione in attività sotto il progetto 034-2024"*, *"Sposta la deadline di #626 al 20 gennaio"*, *"Chiudi come completato il task 'Validazione IDC'"*.

- **Claude Desktop ti chiede il permesso per ogni creazione o modifica.** Leggi cosa sta per fare e su quale task. Per gli strumenti `create_task` e `update_task` **non scegliere "Consenti sempre"**: la conferma è la tua protezione contro un'interpretazione sbagliata (per esempio il task sbagliato fra due con nomi simili).
- Valgono le stesse regole di Leaf nel browser: per esempio date e stima di un ramo sono calcolate dai figli, e lo stato di una foglia aperta è automatico. Se una modifica non è ammessa, Claude ti riporta il motivo.
- Se il nodo padre è una **foglia con dei dati** (date, stima, assegnatario, dipendenze...), aggiungendole un sotto-nodo diventa un ramo e quei dati si perdono (come quando lo fai dal browser): Claude in quel caso deve fermarsi e chiederti conferma. Sotto una foglia vuota, per esempio un progetto appena creato, procede senza chiedere.
- Ogni creazione e modifica fatta tramite Claude viene registrata sul server (chi, quando, cosa, e per le modifiche anche i valori di prima): in caso di errore l'amministratore può ricostruire com'era.

Se vuoi riferirti a un task preciso, puoi citare il suo numero (`#626`): è quello che Claude mostra nelle risposte.

## Riservatezza: cose da sapere

- Quando Claude legge i tuoi task, **il contenuto (titoli, descrizioni, messaggi) entra nella conversazione e viene elaborato da Anthropic**, come qualunque altro testo che scrivi a Claude. Usa il connettore secondo le regole aziendali sull'uso degli strumenti di intelligenza artificiale, soprattutto per progetti con informazioni di clienti o riservate.
- Le conversazioni restano nel tuo account Claude. Non incollare il token nelle chat.
- Se pensi che il tuo token sia stato visto da qualcun altro, avvisa subito l'amministratore: lo revoca e te ne emette uno nuovo.

## Se qualcosa non funziona

| Sintomo | Cosa controllare |
|---|---|
| Claude non mostra lo strumento Leaf | Con l'estensione: in *Impostazioni → Estensioni* *Leaf* deve essere attiva. Con l'installazione manuale: hai riavviato Claude Desktop *completamente*? Il file JSON è valido (virgole e parentesi, backslash raddoppiati)? In Impostazioni → Sviluppatore il server `leaf` deve risultare *running*. |
| *"Impossibile raggiungere Leaf"* | Sei collegato alla rete aziendale o alla VPN? Prova ad aprire `http://192.168.13.114:8000` nel browser. Se non si apre nemmeno lì, il server Leaf è spento o irraggiungibile: avvisa l'amministratore. |
| *"Token non valido o revocato"* | Il token è stato copiato per intero, senza spazi? Se sì, chiedine uno nuovo all'amministratore. |
| *"Il server Leaf non ha ancora l'endpoint /mcp"* | Il tuo `leaf_mcp.py` è più recente del server Leaf: avvisa l'amministratore. |
| *"Connettore non configurato"* | Con l'estensione: compila indirizzo e token nelle sue impostazioni. Con l'installazione manuale: mancano `LEAF_URL` o `LEAF_TOKEN` nel blocco `env` del file di configurazione. |
| Il server `leaf` risulta in errore (installazione manuale) | Controlla che `command` punti a un vero `python.exe` e che `args` punti al file `leaf_mcp.py` nel posto giusto. Il log si trova in `%APPDATA%\Claude\logs\mcp-server-leaf.log`. |
| Claude non trova un task che vedi in Leaf | Il connettore mostra gli stessi task del tuo utente. Prova con `search_tasks` ("cerca ...") e verifica di aver usato lo stesso utente. |

Se cambi PC, reinstalla l'estensione (o rifai l'installazione manuale) con lo stesso token, o chiedine uno nuovo.

---

## Per l'amministratore di Leaf

Una tantum, sul PC dove gira il server Leaf:

1. **Aggiorna il database** (non distruttivo, rieseguibile): `python migrate_api_tokens.py`. Aggiunge la colonna `users.api_token_hash`.
2. **Riavvia il server Leaf** per caricare il nuovo codice di autenticazione.
3. **Emetti un token per ogni collega**:

   ```
   python manage_users.py create-token --username mario
   ```

   Il token viene mostrato una sola volta (nel database si conserva solo l'hash). Consegnalo al collega in modo riservato. Rieseguire il comando per lo stesso utente emette un nuovo token e **invalida il precedente**.
4. **Revoca un accesso**: `python manage_users.py revoke-token --username mario`.
5. **Abilita creazione e modifica dei task** (di default il token è in sola lettura): `python manage_users.py grant-token-write --username mario`; per tornare alla sola lettura: `revoke-token-write`. `list-users` mostra chi ha il token e con quali permessi. Vale subito lato server, senza riavviarlo. Il collega non deve reinstallare nulla, ma deve **riavviare l'estensione** (in *Impostazioni → Estensioni* spegnere e riaccendere *Leaf*, oppure chiudere del tutto e riaprire Claude Desktop): Claude Desktop legge l'elenco degli strumenti solo all'avvio dell'estensione, e una nuova conversazione non basta.
6. **Registro delle scritture**: ogni creazione o modifica tentata tramite Claude finisce nella tabella `mcp_audit_log` (utente, strumento, dati, esito, id del task; per `update_task` anche i valori precedenti, in `arguments` → `prima`).

**Estensione `leaf.mcpb`.** È il file da consegnare ai colleghi (si trova in `leaf_mcp/`). Va rigenerata solo se cambiano `leaf_mcp/mcpb/manifest.json` o `leaf_mcp/mcpb/server/index.js`: alza `version` nel manifest e lancia `python leaf_mcp/build_mcpb.py`.

**Come è fatto.** L'estensione (o `leaf_mcp.py`, nell'installazione manuale) sui PC è solo un ponte: inoltra ogni richiesta di Claude a `POST /mcp` sul server Leaf, dove stanno tutti gli strumenti (`leaf_mcp_server.py`). Per aggiungere o modificare uno strumento basta aggiornare e riavviare il server: **sui PC dei colleghi non va reinstallato nulla**. (Chi avesse ancora la prima versione dello script, quella che conteneva gli strumenti, continua a funzionare, ma conviene sostituirla con la nuova.)

Note:
- Il token identifica l'utente come il login, ma sulle normali pagine/API di Leaf consente **solo richieste in lettura** (GET): qualunque tentativo di scrittura riceve `403`. L'unica eccezione è `POST /mcp`, l'ingresso del connettore: lì gli strumenti che scrivono sono `create_task` e `update_task`, visibili e utilizzabili solo dagli utenti abilitati con `grant-token-write`, e che passano dalle stesse regole di Leaf usate dal browser. Cancellazioni, spostamenti e deleghe restano possibili solo dal browser. `/mcp` accetta solo il token, non il login del browser. Ogni collega vede solo ciò che vedrebbe accedendo da browser; un superuser con token vede comunque solo i propri dati, non la vista di supervisione.
- Leaf gira in HTTP semplice sulla LAN: il token viaggia in chiaro sulla rete interna, come già le password del login. Non esporre Leaf fuori dalla rete aziendale senza HTTPS.
- Per verificare il connettore senza Claude, dal PC del collega: `curl -H "Authorization: Bearer <token>" http://192.168.13.114:8000/me` deve rispondere con il suo utente.
