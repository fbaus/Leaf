// Connettore Leaf per Claude Desktop (estensione .mcpb): ponte stdio → HTTP.
//
// Gemello in JavaScript di leaf_mcp/leaf_mcp.py: Claude Desktop lo esegue con il
// Node.js che ha già incorporato, quindi sul PC non serve installare né Python né Node.
// Non conosce i tool: inoltra ogni messaggio JSON-RPC (uno per riga su stdin) a
// POST {LEAF_URL}/mcp con il token personale e scrive la risposta su stdout.
// Tutta la logica sta sul server Leaf (leaf_mcp_server.py).
//
// LEAF_URL e LEAF_TOKEN arrivano dalla configurazione dell'estensione (manifest.json,
// user_config); il token è conservato da Claude Desktop in Gestione credenziali di Windows.
// Solo moduli integrati di Node: nessuna dipendenza.

"use strict";

const http = require("http");
const https = require("https");
const readline = require("readline");

const TIMEOUT_MS = 30000;

class BridgeError extends Error {}

function log(text) {
  process.stderr.write(`leaf_mcp: ${text}\n`);
}

function send(message) {
  process.stdout.write(JSON.stringify(message) + "\n");
}

function postToLeaf(rawMessage) {
  const base = (process.env.LEAF_URL || "").trim().replace(/\/+$/, "");
  const token = (process.env.LEAF_TOKEN || "").trim();
  if (!base || !token) {
    return Promise.reject(new BridgeError(
      "Connettore non configurato: mancano l'indirizzo di Leaf e/o il token nelle impostazioni " +
      "dell'estensione Leaf in Claude Desktop (vedi la guida)."
    ));
  }
  let url;
  try {
    url = new URL(base + "/mcp");
  } catch (e) {
    return Promise.reject(new BridgeError(`Indirizzo di Leaf non valido: ${base}`));
  }
  const body = Buffer.from(rawMessage, "utf8");
  const client = url.protocol === "https:" ? https : http;

  return new Promise((resolve, reject) => {
    const req = client.request(url, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${token}`,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Content-Length": body.length,
      },
      timeout: TIMEOUT_MS,
    }, (res) => {
      const chunks = [];
      res.on("data", (c) => chunks.push(c));
      res.on("end", () => {
        const text = Buffer.concat(chunks).toString("utf8");
        if (res.statusCode === 401) {
          reject(new BridgeError("Token non valido o revocato: chiedi un nuovo token all'amministratore di Leaf."));
        } else if (res.statusCode === 404 || res.statusCode === 405) {
          reject(new BridgeError("Il server Leaf non ha ancora l'endpoint /mcp: va aggiornato (avvisa l'amministratore)."));
        } else if (res.statusCode >= 400) {
          reject(new BridgeError(`Leaf ha risposto con errore HTTP ${res.statusCode}.`));
        } else {
          resolve(text);
        }
      });
    });
    req.on("timeout", () => req.destroy(new Error("tempo scaduto")));
    req.on("error", (e) => reject(new BridgeError(
      `Impossibile raggiungere Leaf su ${base} (${e.code || e.message}). Controlla di essere in rete ` +
      "aziendale (o VPN) e che il server Leaf sia acceso."
    )));
    req.end(body);
  });
}

async function handleLine(line) {
  let message;
  try {
    message = JSON.parse(line);
  } catch (e) {
    return;
  }
  const isObject = message !== null && typeof message === "object" && !Array.isArray(message);
  const id = isObject ? message.id : undefined;
  let body;
  try {
    body = await postToLeaf(line);
  } catch (e) {
    const text = e instanceof BridgeError ? e.message : `Errore inatteso del connettore: ${e}`;
    log(text);
    if (id === undefined || id === null) return; // notifica: nessuno aspetta una risposta
    if (message.method === "tools/call") {
      // come risultato del tool, così Claude legge il motivo e lo riferisce all'utente
      send({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text }], isError: true } });
    } else {
      send({ jsonrpc: "2.0", id, error: { code: -32603, message: text } });
    }
    return;
  }
  if (body.trim()) { // le notifiche ricevono 202 senza corpo
    try {
      send(JSON.parse(body)); // ricodifica su una sola riga
    } catch (e) {
      log(`risposta non JSON da Leaf: ${body.slice(0, 200)}`);
      if (id !== undefined && id !== null) {
        send({ jsonrpc: "2.0", id, error: { code: -32603, message: "Risposta non valida dal server Leaf." } });
      }
    }
  }
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
const pending = new Set();
rl.on("line", (line) => {
  line = line.trim();
  if (!line) return;
  const p = handleLine(line).finally(() => pending.delete(p));
  pending.add(p);
});
// a stdin chiuso (Claude Desktop si chiude) aspetta le richieste in corso, poi esce
rl.on("close", () => Promise.allSettled([...pending]).then(() => process.exit(0)));
