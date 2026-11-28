# kicad-librarian-mcp

An MCP server that lets Claude manage your KiCad 10 part libraries: find parts,
import symbols/footprints/3D models from LCSC, keep every part tagged with MPN,
manufacturer and distributor part numbers, and keep one-library-per-category
libraries organised.

Status: **alpha (0.1.0)**. Library tools, LCSC import, Mouser + DigiKey lookups, datasheets,
generated symbols and footprints, live board checks and project setup profiles are in
place. Developed and used on Windows; Linux is covered by the tests, macOS is untested. See
[Known limitations](#known-limitations) and the [changelog](CHANGELOG.md).

## What it can do

| Tool | What it does | Writes? |
| --- | --- | --- |
| `library_status` | Show config, library root, KiCad paths, kicad-cli | – |
| `list_libraries` | Your libraries (or all, incl. KiCad stock) from the lib tables | – |
| `search_library` | Keyword search of symbols or footprints | – |
| `find_part` | Exact lookup by MPN / LCSC / Mouser / DigiKey number | – |
| `get_symbol` | Full details of one symbol | – |
| `classify_part` | Suggest the category library for a part | – |
| `audit_libraries` | Missing fields, broken footprints, duplicates, mis-filed parts | – |
| `update_symbol_fields` | Set MPN, Manufacturer, distributor IDs, datasheet, … | yes |
| `move_symbol` | Move a symbol to another category library | yes |
| `create_category_library` | New symbol + footprint library, registered in KiCad | yes |
| `register_libraries` | Re-register libraries under `library_root` that dropped out of KiCad's tables | yes |
| `validate_library` | Load-check a library with `kicad-cli` | – |
| `search_lcsc` | Search LCSC/JLCPCB (stock, price, basic/extended) | – |
| `import_from_lcsc` | Import symbol + footprint + 3D model into the right category, then fill details from distributors | yes |
| `search_parts` | Search LCSC, Mouser and DigiKey at once; results merged by MPN | – |
| `get_part` | Exact lookup by MPN or any distributor number, full parameters + datasheet | – |
| `match_part` | Is this part already in my libraries? Exact match or close MPN variants | – |
| `enrich_symbol` | Fill manufacturer, description, datasheet and LCSC/Mouser/DigiKey numbers | yes |
| `fetch_datasheet` | Download a datasheet PDF and return the text of chosen pages | cache only |
| `create_symbol` | Box symbol from a pin table (supplies top, grounds bottom, inputs left, outputs right) | yes |
| `create_footprint` | SOIC/SOP/TSSOP, SOT-23, QFN/DFN, chip and pin-header footprints from package dimensions (IPC-7351 nominal) | yes |
| `set_footprint_model` | Attach a 3D model to a footprint | yes |
| `list_profiles` / `get_profile` | Project setup profiles: built-in JLCPCB and PCBWay 2/4-layer starters plus your own | – |
| `save_profile` / `capture_profile` | Save a profile, or capture one from a project you like | profile files |
| `compare_project` | How a project's design rules, presets, net classes, stackup … differ from a profile | – |
| `apply_profile` | Write a profile into a project (closed in KiCad; text variables also live) | yes |
| `new_project` | New project folder set up from a profile | yes |
| `save_template` | Profile as a KiCad template for File → New Project from Template | yes |
| `board_status` | Connect to the running KiCad and report the open board | – |
| `board_parts` | Footprints on the open board with their MPN / manufacturer / distributor fields | – |
| `check_board` | Board vs. libraries: missing fields, footprints changed in the library, MPNs not in your libraries, symbols with newer fields | – |
| `board_bom` | BOM grouped by MPN, optionally with stock and cheapest in-stock price per line for N boards | – |
| `select_board_parts` | Select footprints in the PCB editor (e.g. the ones check_board flagged) | selection only |

Every tool carries MCP hints (read-only, destructive, idempotent, open-world) matching the
*Writes?* column, so clients can ask for confirmation only where it matters.

Safety:

* Writes only happen inside `library_root`. KiCad's stock libraries are never modified.
* Every changed file is backed up first to `<library_root>/.librarian-backups/<timestamp>/`.
* Imports default to `dry_run=True` so Claude shows you the plan first.
* After importing, the file is load-checked with `kicad-cli` when available.

### Project setup profiles

A profile is a small TOML file holding what you'd otherwise redo in Board Setup for
every project: design rules (fab minimums), track/via/diff-pair presets, net classes
and their net patterns, text/graphics defaults, stackup and board thickness, text
variables and custom DRC rules (`.kicad_dru`). Built-in starters live in
`src/kicad_librarian/profiles/`; your own go in the `profiles` folder next to your
config. Copy a starter and adjust it, or capture one from a project.

These settings live in the project files (`.kicad_pro`, `.kicad_dru`, `.kicad_pcb`),
which KiCad rewrites when it saves, so `apply_profile` only writes while the project is
closed in KiCad (it checks KiCad's lock files) and backs files up to
`<project>/.librarian-backups/`. When the project is open, sections KiCad's API can set
are applied live (in KiCad 10 that's text variables); the rest are reported as skipped.
Each section has a file handler and, where the API allows, a live one
(`IPC_HANDLERS` in `projects.py`), so new KiCad API commands slot in there.

The starter fab values come from each fab's capabilities page (see each profile's
`source`) and change over time. Check them before relying on them for a tight design.

### Live board tools

The board tools talk to the running KiCad over its IPC API (KiCad 10 covers the PCB
editor only; schematic tools will follow with KiCad 11). Enable it once in KiCad under
*Preferences → Plugins → Enable IPC API server*, restart KiCad, and open your board in
the PCB editor. Board footprints carry the schematic's fields after *Update PCB from
Schematic*, so the tools see MPN, Manufacturer and distributor numbers there. They only
read the board (and change the selection); nothing on the board is modified.

### Getting KiCad to see changes

KiCad 10's API has no way to reload libraries, so:

* **New or changed parts in an existing library** show up the next time you open the
  symbol chooser or footprint browser. KiCad notices the file changed.
* **A new library** needs a KiCad restart, because KiCad reads its library tables only at
  startup. To avoid this, create all your category libraries up front
  (`create_category_library` for each one), and restart KiCad once.
* If KiCad is open when a library is registered, and you then change something in
  *Preferences → Manage Symbol/Footprint Libraries* and press OK, KiCad saves its older
  copy of the table and drops the new entry. `library_status` warns about libraries
  that went missing like this, and `register_libraries` puts them back.

Category names must not clash with KiCad's stock libraries (`Analog`, `Interface`,
`Sensor`, `Connector`, …). The defaults use `Analog_ICs` and `Interface_ICs` for that reason.

### Updating the server

Quit Claude Desktop from the tray icon (closing the window leaves the server running),
update (`git pull`, then `pip install -e .` if dependencies changed), and start it again.
`library_status` shows the running `version`.

## Why files, not the KiCad IPC API?

KiCad 10's IPC API only talks to the PCB editor. It has no access to symbol
libraries, footprint libraries, library tables or the schematic editor, so this
server edits the library files directly (they are plain S-expressions) and uses
`kicad-cli` to verify them. Live-KiCad features will use the IPC API once KiCad
11 makes the schematic API stable.

## Install

Requires Python 3.11+ and KiCad 10 on Windows or Linux.

```bash
git clone https://github.com/colton-mcgraw/kicad-librarian-mcp.git
cd kicad-librarian-mcp
python -m venv .venv
# Windows:  .venv\Scripts\activate      Linux: source .venv/bin/activate
pip install -e .
```

Then copy `examples/config.toml` to

* Windows: `%APPDATA%\kicad-librarian\config.toml`
* Linux: `~/.config/kicad-librarian/config.toml`
* macOS (untested): `~/Library/Application Support/kicad-librarian/config.toml`

and set `library_root` to the folder holding your category libraries.

### Distributor keys (optional)

LCSC works without a key. For Mouser and DigiKey add keys to the `[mouser]` and
`[digikey]` sections of the config (see `examples/config.toml`), or set
`MOUSER_API_KEY`, `DIGIKEY_CLIENT_ID` and `DIGIKEY_CLIENT_SECRET`.

* **Mouser:** sign in to My Mouser and fill in the [Search API request form](https://www.mouser.com/api-search/).
  The key arrives by email. Limits: 30 calls/minute, 1,000/day.
* **DigiKey:** at [developer.digikey.com](https://developer.digikey.com/) create an
  organization and a **production** app (sandbox apps return fake data), and subscribe it
  to *Product Information V4*. Copy its client ID and secret. Use any callback URL,
  e.g. `https://localhost`. Only the 2-legged flow is used, so no browser login is needed.

`library_status` shows which distributors are configured. Responses are cached for
24 hours to stay inside the daily quotas.

### Claude Desktop

Edit Claude Desktop's config (Settings → Developer → Edit Config), which is
`%APPDATA%\Claude\claude_desktop_config.json` on Windows and
`~/.config/Claude/claude_desktop_config.json` on Linux:

Windows:

```json
{
  "mcpServers": {
    "kicad-librarian": {
      "command": "C:\\path\\to\\kicad-librarian-mcp\\.venv\\Scripts\\python.exe",
      "args": ["-m", "kicad_librarian"]
    }
  }
}
```

Linux:

```json
{
  "mcpServers": {
    "kicad-librarian": {
      "command": "/path/to/kicad-librarian-mcp/.venv/bin/python",
      "args": ["-m", "kicad_librarian"]
    }
  }
}
```

Launching through the venv's Python (rather than `kicad-librarian-mcp.exe`) matters on
Windows: a running `.exe` is locked, so `pip install -e .` fails while Claude Desktop is
open. pip never rewrites `python.exe`, so updates install cleanly.

Restart Claude Desktop, then ask: *"Run library_status and audit my libraries."*

If `kicad-cli` isn't found automatically, set `kicad_cli = "C:/Program Files/KiCad/10.0/bin/kicad-cli.exe"`
in the config.

## Example prompts

* "Do I already have a TPS62130 in my libraries?"
* "Find a 3.3V LDO on LCSC that's a basic part in SOT-223 and add it to my libraries."
* "Audit my libraries and fill in missing manufacturers from the MPNs."
* "Move every connector that ended up in Misc into Connectors."
* "Fill in Mouser and DigiKey numbers for everything in my Power library."
* "Read the NCP1608 datasheet and check the symbol's pinout against it."
* "This part isn't on LCSC. Make a symbol and footprint for it from the datasheet."

Generated footprints use IPC-7351 nominal land math from the package drawing. They are a
good starting point, but when the datasheet gives a recommended land pattern, compare
against it before ordering boards.

## Known limitations

* **KiCad 10 only.** Its API covers the PCB editor, so there are no schematic tools yet,
  and a newly registered library needs a KiCad restart (see *Getting KiCad to see changes*).
* **Project settings are written only while the project is closed in KiCad.** With it
  open, only text variables can be set.
* **LCSC search and import use unofficial endpoints** (jlcsearch, EasyEDA) that can
  change or disappear without notice. Mouser and DigiKey use their official APIs.
* **Generated footprints are IPC-7351 nominal**, and generated symbols are plain boxes.
  Check both against the datasheet before ordering boards.
* **macOS is untested.** The paths are in place and CI runs the tests there, but nobody
  has used it with a real KiCad install.
* Distributor keys sit in plain text in the config file.

## Development

```bash
pip install -e '.[dev]'
pytest
```

Tests use a fake KiCad config directory and never touch real libraries. A few tests run
the real `kicad-cli` to confirm KiCad loads what the server writes; they are skipped when
KiCad isn't installed.

**Hot reload.** Start the server with `--reload` (`"args": ["-m", "kicad_librarian", "--reload"]`
in the Claude Desktop config) or set `KICAD_LIBRARIAN_RELOAD=1`, and it runs under a
supervisor that restarts it whenever a `.py` file in the package changes, so the next tool
call uses the new code without restarting Claude Desktop. `library_status` shows
`server_reloads`. Changes to `supervisor.py` itself still need a Desktop restart. This is
off by default and meant for a source checkout only: on an installed copy it could
restart into files an upgrade is still replacing.

## Licensing

GPL-3.0-or-later, the same licence as KiCad (see LICENSE). LCSC import runs [easyeda2kicad](https://github.com/uPesy/easyeda2kicad.py)
(AGPL-3.0) as a separate process; it is not linked into this code. PDF text uses
[pypdf](https://github.com/py-pdf/pypdf) (BSD). LCSC search
uses the community [jlcsearch](https://jlcsearch.tscircuit.com) index. Both rely
on unofficial endpoints that may change.
