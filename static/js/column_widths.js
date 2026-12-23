import { localRect } from "./zoom.js";

// Larghezze in px delle colonne di una tabella che non va mai a capo (.leaves-table-fit),
// condivise da Foglie e Banane: prima si misura il contenuto, poi ogni vista decide.

// larghezza di ogni colonna quando nessuna cella è troncata
export function measureNaturalWidths(table) {
  table.querySelector("colgroup")?.remove();
  table.style.tableLayout = "auto";
  table.style.width = "max-content";
  return [...table.tHead.rows[0].children].map((th) => Math.ceil(localRect(th).width));
}

export function applyColumnWidths(table, widths) {
  table.querySelector("colgroup")?.remove();
  const colgroup = document.createElement("colgroup");
  widths.forEach((w) => {
    const col = document.createElement("col");
    col.style.width = `${w}px`;
    colgroup.appendChild(col);
  });
  table.insertBefore(colgroup, table.firstChild);
  table.style.tableLayout = "fixed";
  table.style.width = `${widths.reduce((a, b) => a + b, 0)}px`;
}
