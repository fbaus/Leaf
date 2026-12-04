"""Connettore Leaf per Claude Desktop: ponte stdio → HTTP.

Claude Desktop lancia questo script sul PC dell'utente e gli parla MCP (JSON-RPC, un
messaggio per riga) su stdin/stdout. Lo script non conosce i tool: inoltra ogni messaggio
così com'è a POST {LEAF_URL}/mcp con il token personale e riscrive la risposta su stdout.
Tutta la logica sta sul server Leaf (leaf_mcp_server.py), quindi aggiungere o cambiare un
tool non richiede di aggiornare questo file. Solo libreria standard: nessun `pip install`.

Perché un ponte locale e non un connettore remoto: i connettori remoti di Claude vengono
contattati dal cloud di Anthropic, che non raggiunge il server Leaf in rete aziendale.

Configurazione (variabili d'ambiente, impostate nel config di Claude Desktop):
  LEAF_URL    indirizzo di Leaf, es. http://192.168.13.114:8000
  LEAF_TOKEN  token personale (lo emette l'amministratore: manage_users.py create-token)

Vedi GUIDA_CONNETTORE_CLAUDE.md per l'installazione.
"""

import json
import os
import sys
import urllib.error
import urllib.request

HTTP_TIMEOUT_SECONDS = 30


class BridgeError(Exception):
    """Errore comprensibile da mostrare a Claude (e quindi all'utente)."""


def post_to_leaf(raw_message):
    base = os.environ.get("LEAF_URL", "").strip().rstrip("/")
    token = os.environ.get("LEAF_TOKEN", "").strip()
    if not base or not token:
        raise BridgeError(
            "Connettore non configurato: mancano LEAF_URL e/o LEAF_TOKEN nella configurazione "
            "di Claude Desktop (vedi la guida)."
        )
    request = urllib.request.Request(
        base + "/mcp",
        data=raw_message.encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise BridgeError("Token non valido o revocato: chiedi un nuovo token all'amministratore di Leaf.")
        if e.code in (404, 405):
            raise BridgeError(
                "Il server Leaf non ha ancora l'endpoint /mcp: va aggiornato (avvisa l'amministratore)."
            )
        raise BridgeError(f"Leaf ha risposto con errore HTTP {e.code}.")
    except (urllib.error.URLError, TimeoutError) as e:
        reason = getattr(e, "reason", e)
        raise BridgeError(
            f"Impossibile raggiungere Leaf su {base} ({reason}). Controlla di essere in rete "
            "aziendale (o VPN) e che il server Leaf sia acceso."
        )


def send(message):
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_line(line):
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        return
    request_id = message.get("id") if isinstance(message, dict) else None
    try:
        body = post_to_leaf(line)
    except BridgeError as e:
        print(f"leaf_mcp: {e}", file=sys.stderr)
        if request_id is None:
            return  # notifica: nessuno aspetta una risposta
        if message.get("method") == "tools/call":
            # come risultato del tool, così Claude legge il motivo e lo riferisce all'utente
            send({"jsonrpc": "2.0", "id": request_id,
                  "result": {"content": [{"type": "text", "text": str(e)}], "isError": True}})
        else:
            send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32603, "message": str(e)}})
        return
    if body.strip():  # le notifiche ricevono 202 senza corpo
        # ricodifica su una sola riga: stdio MCP vuole un messaggio per riga
        send(json.loads(body))


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        line = line.strip()
        if line:
            handle_line(line)


if __name__ == "__main__":
    main()
