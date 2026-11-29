# kicad-librarian-mcp

An MCP server that lets Claude manage your KiCad 10 part libraries: find parts,
import symbols/footprints/3D models from LCSC, keep every part tagged with MPN,
manufacturer and distributor part numbers, and keep one-library-per-category
libraries organised.

Status: **alpha (0.1.0a1)**. Library tools, LCSC import, Mouser + DigiKey lookups, datasheets,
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

## Why files, not the KiCad IPC API?

KiCad 10's IPC API only talks to the PCB editor. It has no access to symbol
libraries, footprint libraries, library tables or the schematic editor, so this
server edits the library files directly (they are plain S-expressions) and uses
`kicad-cli` to verify them. Live-KiCad features will use the IPC API once KiCad
11 makes the schematic API stable.

## Install

You need KiCad 10 on Windows, Linux or macOS (untested). Start KiCad once before
installing (open the symbol and footprint editors so it creates its library tables),
then close it.

### The app (nothing else to install)

Download the file for your system from the
[latest release](https://github.com/colton-mcgraw/kicad-librarian-mcp/releases/latest).
It contains Python and everything else the server needs.

* **Windows:** double-click `kicad-librarian-windows-x64.exe`. Windows may say it
  "protected your PC" because the file isn't signed: choose *More info → Run anyway*.
* **macOS (Apple Silicon):** in Terminal, `chmod +x kicad-librarian-macos-arm64`,
  then `xattr -d com.apple.quarantine kicad-librarian-macos-arm64` (the file isn't
  signed, so macOS blocks it otherwise) and `./kicad-librarian-macos-arm64`.
* **Linux:** `chmod +x kicad-librarian-linux-x64 && ./kicad-librarian-linux-x64` in a
  terminal.

It runs the setup described below, keeps a copy of itself in your user folder
(`%LOCALAPPDATA%\kicad-librarian\bin` on Windows) and points Claude Desktop at that
copy, so the download can be deleted. To update, quit Claude Desktop from its tray icon
and run the newer download the same way.

### With Python

If you have Python 3.11+, download
[`install.py`](https://raw.githubusercontent.com/colton-mcgraw/kicad-librarian-mcp/main/install.py)
and run it:

```bash
python install.py
```

### What the setup does

`install.py` installs the server into its own Python environment first; the app needs
no such step. Either way the setup then asks where your libraries should live, shows
what it is about to do, and:

* writes the config file (`%APPDATA%\kicad-librarian\config.toml` on Windows,
  `~/.config/kicad-librarian/config.toml` on Linux);
* creates the library folder with `symbols`, `footprints` and `3dmodels` inside;
* defines a KiCad path variable (`MY_LIBS`) pointing at that folder and registers a
  symbol and footprint library per category in KiCad's global library tables, so one
  KiCad start picks them all up;
* adds the server to Claude Desktop's `claude_desktop_config.json`, keeping your other
  servers.

Then start KiCad, quit Claude Desktop from its tray icon and start it again, and ask:
*"Run library_status and audit my libraries."*

The setup is safe to repeat: it only does what is still missing, checks everything
before writing anything, and backs up each file it changes (KiCad's and Claude's under
`.librarian-backups` next to the config file). It refuses to run while KiCad is open,
because KiCad would overwrite the changes when it closes. Libraries already in the
folder are registered rather than replaced.

Options, for `python install.py ...` or `kicad-librarian-windows-x64.exe setup ...`
(`--help` after `setup` lists them all):

| Option | Effect |
| --- | --- |
| `--dry-run` | Show what would be done and stop |
| `--library-root DIR` | Library folder (default `Documents/KiCad/my-libraries`) |
| `--categories A,B,C` | Category libraries to create (`none` for none; default: the built-in set) |
| `--var NAME` | Name of the KiCad path variable (default `MY_LIBS`) |
| `--no-kicad` / `--no-claude` | Leave KiCad's or Claude Desktop's files alone |
| `--yes` | Don't ask for confirmation |

**Updating with Python:** quit Claude Desktop from the tray icon and run `python install.py` again.

**From a checkout** (for development): `git clone` the repository and run its
`install.py`; that installs the checkout in editable mode. Or do it by hand:
`pip install -e .` in a virtual environment, then `python -m kicad_librarian setup`
with that environment's Python. Claude Desktop is pointed at the Python that ran the
setup, launched as `python -m kicad_librarian` rather than the `kicad-librarian-mcp`
executable: on Windows a running `.exe` is locked, which would make updates fail.

If `kicad-cli` isn't found automatically, set
`kicad_cli = "C:/Program Files/KiCad/10.0/bin/kicad-cli.exe"` in the config.

### Distributor keys (optional)

LCSC works without a key. For Mouser and DigiKey add keys to the `[mouser]` and
`[digikey]` sections of the config (the setup leaves commented examples there), or set
`MOUSER_API_KEY`, `DIGIKEY_CLIENT_ID` and `DIGIKEY_CLIENT_SECRET`.

* **Mouser:** sign in to My Mouser and fill in the [Search API request form](https://www.mouser.com/api-search/).
  The key arrives by email. Limits: 30 calls/minute, 1,000/day.
* **DigiKey:** at [developer.digikey.com](https://developer.digikey.com/) create an
  organization and a **production** app (sandbox apps return fake data), and subscribe it
  to *Product Information V4*. Copy its client ID and secret. Use any callback URL,
  e.g. `https://localhost`. Only the 2-legged flow is used, so no browser login is needed.

`library_status` shows which distributors are configured. Responses are cached for
24 hours to stay inside the daily quotas.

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

**Releases.** Pushing a tag `vX.Y.Z` that matches `__version__` runs
`.github/workflows/release.yml`: it tests, builds the standalone executable on Windows,
macOS and Linux with PyInstaller, smoke-tests each one, and publishes them with
`install.py` and checksums as a GitHub release. Tags ending in `aN`, `bN` or `rcN` become
pre-releases. "Run workflow" on the Actions page builds without publishing. To build
locally: `pip install '.[build]'`, then
`pyinstaller --onefile --name kicad-librarian --collect-data kicad_librarian packaging/app.py`.

**Hot reload.** Start the server with `--reload` (`"args": ["-m", "kicad_librarian", "--reload"]`
in the Claude Desktop config) or set `KICAD_LIBRARIAN_RELOAD=1`, and it runs under a
supervisor that restarts it whenever a `.py` file in the package changes, so the next tool
call uses the new code without restarting Claude Desktop. `library_status` shows
`server_reloads`. Changes to `supervisor.py` itself still need a Desktop restart. This is
off by default and meant for a source checkout only: on an installed copy it could
restart into files an upgrade is still replacing.

## Licensing

GPL-3.0-or-later, the same licence as KiCad (see LICENSE). LCSC import runs [easyeda2kicad](https://github.com/uPesy/easyeda2kicad.py)
(AGPL-3.0) as a separate process; it is not linked into this code. The release
executables bundle it together with the other dependencies, each under its own licence. PDF text uses
[pypdf](https://github.com/py-pdf/pypdf) (BSD). LCSC search
uses the community [jlcsearch](https://jlcsearch.tscircuit.com) index. Both rely
on unofficial endpoints that may change.
