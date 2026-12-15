// Pannello Aiuto: legenda schematica di simboli e azioni. Il contenuto è statico in
// index.html, tranne l'elenco degli stati, generato da STATUS_META così resta allineato a
// simboli/colori/etichette reali se cambiano in utils.js.
import { STATUS_META, STATUS_ORDER } from "./utils.js";

const overlay = document.getElementById("help-overlay");

function fillStatusList() {
  const ul = document.getElementById("help-status-list");
  if (ul.childElementCount) return;
  STATUS_ORDER.forEach((s) => {
    const meta = STATUS_META[s];
    const li = document.createElement("li");
    const sym = document.createElement("span");
    sym.className = "help-sym";
    sym.style.color = meta.color;
    sym.textContent = meta.symbol;
    li.append(sym, " " + meta.label);
    ul.appendChild(li);
  });
}

function openHelp() {
  fillStatusList();
  overlay.classList.remove("hidden");
}

function closeHelp() {
  overlay.classList.add("hidden");
}

export function initHelp() {
  document.getElementById("help-btn").addEventListener("click", openHelp);
  document.getElementById("help-close").addEventListener("click", closeHelp);

  // stesso accorgimento di Impostazioni/modale: chiude solo se mousedown e click partono
  // entrambi dallo sfondo
  let mouseDownOnBackdrop = false;
  overlay.addEventListener("mousedown", (e) => {
    mouseDownOnBackdrop = e.target === overlay;
  });
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay && mouseDownOnBackdrop) closeHelp();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !overlay.classList.contains("hidden")) closeHelp();
  });
}
