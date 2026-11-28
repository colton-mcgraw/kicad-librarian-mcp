# Changelog

## Unreleased

Preparing the first alpha.

### Changed

* Hot reload is now opt-in (`--reload` or `KICAD_LIBRARIAN_RELOAD=1`). The server runs
  directly by default, so an upgrade can't restart it into half-replaced files.
  `KICAD_LIBRARIAN_NO_RELOAD` is no longer needed.
* Licence changed from GPL-2.0 to GPL-3.0-or-later, matching KiCad.
* The version is defined once, in `src/kicad_librarian/__init__.py`.

### Fixed

* `apply_profile` could corrupt a board whose title block text contained the text `(setup`:
  the stackup was written inside that string. Section lookup now skips quoted strings.

### Added

* Every tool declares MCP hints: read-only, destructive, idempotent, open-world.
* Tests for the tool layer, project-file writes, and (when KiCad is installed) loading
  generated boards, symbols and footprints with the real `kicad-cli`.
* CI also runs on macOS and Python 3.14.

## 0.1.0 (development history)

* **Project setup profiles**: JLCPCB and PCBWay starters, capture / compare / apply,
  new projects and KiCad templates.
* **Live board tools** over KiCad's IPC API: board parts, checks against the libraries,
  BOM with pricing, selecting parts in the PCB editor.
* **Library table repair**: detect and re-register libraries KiCad dropped from its tables.
* **Creating parts**: symbols from a pin table, IPC-7351 footprints, 3D model links.
* **Distributors**: Mouser and DigiKey lookups, merged search, enrichment, datasheet text.
* **Library core**: search, audit, classify, move, field updates, LCSC search and import.
