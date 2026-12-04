"""Crea leaf_mcp/leaf.mcpb, l'estensione di Claude Desktop da dare ai colleghi.

Uso (dalla cartella del progetto):  python leaf_mcp/build_mcpb.py

Un .mcpb è un archivio zip con manifest.json alla radice: questo script lo crea con
la sola libreria standard, a partire dalla cartella leaf_mcp/mcpb. Va rilanciato dopo
ogni modifica a manifest.json o server/index.js (alzando "version" nel manifest, così
Claude Desktop riconosce l'aggiornamento). In alternativa c'è lo strumento ufficiale:
    npx @anthropic-ai/mcpb validate leaf_mcp/mcpb/manifest.json
    npx @anthropic-ai/mcpb pack leaf_mcp/mcpb leaf_mcp/leaf.mcpb
"""

import json
import os
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(HERE, "mcpb")
OUTPUT = os.path.join(HERE, "leaf.mcpb")
FILES = ["manifest.json", "server/index.js"]
REQUIRED_FIELDS = ["manifest_version", "name", "version", "description", "author", "server"]


def main():
    with open(os.path.join(SOURCE, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    missing = [k for k in REQUIRED_FIELDS if k not in manifest]
    if missing:
        raise SystemExit(f"manifest.json: mancano i campi {missing}")
    entry = manifest["server"]["entry_point"]
    if entry not in FILES:
        raise SystemExit(f"manifest.json: entry_point {entry!r} non è fra i file del pacchetto")

    with zipfile.ZipFile(OUTPUT, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel in FILES:
            z.write(os.path.join(SOURCE, rel), rel)  # separatori "/" nell'archivio
    print(f"Creato {OUTPUT} (versione {manifest['version']}, {os.path.getsize(OUTPUT)} byte)")


if __name__ == "__main__":
    main()
