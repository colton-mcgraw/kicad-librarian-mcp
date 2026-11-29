# Changelog

## 0.1.0a1

First alpha release.

### Changed

* Hot reload is now opt-in (`--reload` or `KICAD_LIBRARIAN_RELOAD=1`). The server runs
  directly by default, so an upgrade can't restart it into half-replaced files.
  `KICAD_LIBRARIAN_NO_RELOAD` is no longer needed.
* Licence changed from GPL-2.0 to GPL-3.0-or-later, matching KiCad.
* `examples/config.toml` moved into the package as the template the setup writes.
* The version is defined once, in `src/kicad_librarian/__init__.py`.

### Fixed

* `apply_profile` could corrupt a board whose title block text contained the text `(setup`:
  the stackup was written inside that string. Section lookup now skips quoted strings.

### Added

* `python -m kicad_librarian setup`: writes the config, creates the library folders,
  defines KiCad's path variable, registers the category libraries and adds the server to
  Claude Desktop's config. Repeatable, with backups and a dry run.
* Standalone executables for Windows, macOS and Linux, built and published by a release
  workflow when a version tag is pushed. They bundle Python and all dependencies, run
  the setup when double-clicked, and install themselves for Claude Desktop to use.
* `install.py`: one-file installer that creates the Python environment, installs the
  server and runs the setup.
* Every tool declares MCP hints: read-only, destructive, idempotent, open-world.
* Tests for the tool layer, project-file writes, and (when KiCad is installed) loading
  generated boards, symbols and footprints with the real `kicad-cli`.
* CI also runs on macOS and Python 3.14.

## Development history

* **Project setup profiles**: JLCPCB and PCBWay starters, capture / compare / apply,
  new projects and KiCad templates.
* **Live board tools** over KiCad's IPC API: board parts, checks against the libraries,
  BOM with pricing, selecting parts in the PCB editor.
* **Library table repair**: detect and re-register libraries KiCad dropped from its tables.
* **Creating parts**: symbols from a pin table, IPC-7351 footprints, 3D model links.
* **Distributors**: Mouser and DigiKey lookups, merged search, enrichment, datasheet text.
* **Library core**: search, audit, classify, move, field updates, LCSC search and import.
