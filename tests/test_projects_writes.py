"""Project profiles: the write path (backups, dry runs, idempotence, keeping unrelated data)."""

import json
from pathlib import Path

import pytest

from kicad_librarian import backup, projects, sexpr
from kicad_librarian.config import Config
from kicad_librarian.library import LibraryError

BUILTINS = ["jlcpcb-2layer", "jlcpcb-4layer", "pcbway-2layer", "pcbway-4layer"]


@pytest.fixture(autouse=True)
def user_cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD_LIBRARIAN_CONFIG", str(tmp_path / "cfg" / "config.toml"))
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "kicad"))


def _new(tmp_path, profile="jlcpcb-2layer", name="p"):
    projects.new_project(str(tmp_path), name, projects.load_profile(profile), dry_run=False)
    return tmp_path / name / f"{name}.kicad_pro"


def _other():
    """pcbway-2layer, changed so every section differs from a jlcpcb-2layer project."""
    p = projects.load_profile("pcbway-2layer")
    return dict(p, board=dict(p["board"], finish="ENIG", thickness=1.2),
                presets=dict(p["presets"], track_widths=[0.2, 0.3]))


def _snapshot(d):
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def test_apply_backs_up_every_changed_file(tmp_path):
    pro = _new(tmp_path)
    before = _snapshot(pro.parent)
    res = projects.apply(pro, _other(), None, None, dry_run=False)
    assert res["status"] == "applied"
    changed = {p for p in before if (pro.parent / p).read_bytes() != before[p]}
    assert changed == {"p.kicad_pro", "p.kicad_pcb", "p.kicad_dru"}
    assert {Path(f).name for f in res["files"]} == changed
    bdir = backup.backup_dir(pro.parent)
    for f in res["files"]:
        name = Path(f).name
        assert (bdir / name).read_bytes() == before[name], name
    # a second apply in the same session keeps the oldest (pre-change) copy
    projects.apply(pro, projects.load_profile("jlcpcb-2layer"), None, None, dry_run=False)
    assert (bdir / "p.kicad_pro").read_bytes() == before["p.kicad_pro"]


def test_dry_run_changes_nothing(tmp_path):
    pro = _new(tmp_path)
    before = _snapshot(pro.parent)
    res = projects.apply(pro, _other(), None, None, dry_run=True)
    assert res["status"] == "dry_run" and res["actions"] and len(res["files"]) == 3
    assert _snapshot(pro.parent) == before
    assert not (pro.parent / ".librarian-backups").exists()


@pytest.mark.parametrize("start,profile", [("jlcpcb-2layer", "pcbway-2layer"),
                                           ("jlcpcb-4layer", "pcbway-4layer")])
def test_apply_is_idempotent(tmp_path, start, profile):
    pro = _new(tmp_path, start)
    prof = projects.load_profile(profile)
    projects.apply(pro, prof, None, None, dry_run=False)
    assert projects.compare(pro, prof)["differences"] == []
    files = ("p.kicad_pro", "p.kicad_pcb", "p.kicad_dru")
    first = {f: (pro.parent / f).read_bytes() for f in files}
    projects.apply(pro, prof, None, None, dry_run=False)
    assert {f: (pro.parent / f).read_bytes() for f in files} == first
    assert projects.compare(pro, prof)["differences"] == []


def test_sections_filter_only_touches_named_sections(tmp_path):
    pro = _new(tmp_path)
    jlc = projects.load_profile("jlcpcb-2layer")
    pcbway = _other()
    pcb_before = pro.with_suffix(".kicad_pcb").read_bytes()
    dru_before = pro.with_suffix(".kicad_dru").read_bytes()
    data_before = json.loads(pro.read_text())

    res = projects.apply(pro, pcbway, None, ["rules"], dry_run=False)
    assert res["files"] == [str(pro)]
    assert pro.with_suffix(".kicad_pcb").read_bytes() == pcb_before
    assert pro.with_suffix(".kicad_dru").read_bytes() == dru_before
    after = json.loads(pro.read_text())
    assert after["board"]["design_settings"]["rules"] == {**data_before["board"]["design_settings"]["rules"],
                                                          **pcbway["rules"]}
    for k in ("track_widths", "via_dimensions", "defaults"):
        assert after["board"]["design_settings"][k] == data_before["board"]["design_settings"][k]
    assert after["net_settings"] == data_before["net_settings"]
    left = {d["setting"].split(".")[0] for d in projects.compare(pro, pcbway)["differences"]}
    assert "rules" not in left and {"presets", "board", "custom_rules"} <= left
    assert projects.compare(pro, jlc)["differences"] != []


def test_unknown_section_is_rejected(tmp_path):
    pro = _new(tmp_path)
    before = _snapshot(pro.parent)
    with pytest.raises(LibraryError, match="unknown sections"):
        projects.apply(pro, projects.load_profile("pcbway-2layer"), None, ["rules", "stackup"], dry_run=False)
    assert _snapshot(pro.parent) == before


def test_unrelated_project_data_survives(tmp_path):
    pro = _new(tmp_path)
    data = json.loads(pro.read_text())
    data["schematic"] = {"drawing": {"default_line_thickness": 6.0}, "legacy_lib_dir": ""}
    data["pcbnew"] = {"page_layout_descr_file": "custom.kicad_wks"}
    data["libraries"] = {"pinned_symbol_libs": ["Power"]}
    data["text_variables"] = {"MINE": "keep"}
    data["board"]["design_settings"]["rules"]["max_error"] = 0.005  # not a profile key
    power = next(c for c in data["net_settings"]["classes"] if c["name"] == "Power")
    power["pcb_color"] = "rgb(255, 0, 0)"
    data["net_settings"]["classes"].append({"name": "Analog", "clearance": 0.3, "priority": 5})
    pro.write_text(json.dumps(data, indent=2))

    pcb = pro.with_suffix(".kicad_pcb")
    extra = ('\t(gr_line\n\t\t(start 0 0)\n\t\t(end 10 0)\n\t\t(layer "Edge.Cuts")\n'
             '\t\t(uuid "11111111-2222-3333-4444-555555555555")\n\t)\n'
             '\t(gr_text "keep (me) \\"quoted\\""\n\t\t(at 5 5 0)\n\t\t(layer "F.SilkS")\n\t)\n')
    text = pcb.read_text().replace('(material "FR4")', '(material "FR-4 (TG170)")')
    text = text.replace("\t(embedded_fonts no)\n)", extra + "\t(embedded_fonts no)\n)")
    pcb.write_text(text)

    pcbway = projects.load_profile("pcbway-2layer")
    res = projects.apply(pro, dict(pcbway, text_variables={"COMPANY": "Acme"}), None, None, dry_run=False)
    assert res["status"] == "applied" and not res["skipped"]
    after = json.loads(pro.read_text())
    for k in ("schematic", "pcbnew", "libraries"):
        assert after[k] == data[k]
    assert after["text_variables"] == {"MINE": "keep", "COMPANY": "Acme"}
    assert after["board"]["design_settings"]["rules"]["max_error"] == 0.005
    classes = {c["name"]: c for c in after["net_settings"]["classes"]}
    assert classes["Power"]["pcb_color"] == "rgb(255, 0, 0)" and classes["Power"]["track_width"] == 0.5
    assert classes["Analog"] == {"name": "Analog", "clearance": 0.3, "priority": 5}

    new_pcb = pcb.read_text()
    assert extra in new_pcb
    assert "(pad_to_mask_clearance 0)" in new_pcb and "(tenting" in new_pcb
    assert "TG170" not in new_pcb  # the stackup itself was replaced, not duplicated
    tree = sexpr.parse(new_pcb)
    assert len(sexpr.find_all(sexpr.find(tree, "setup"), "stackup")) == 1
    assert projects.read_board_setup(new_pcb)["finish"] == "HAL lead-free"


def test_section_names_inside_strings_dont_confuse_board_writer(tmp_path):
    pro = _new(tmp_path)
    pcb = pro.with_suffix(".kicad_pcb")
    tb = '\t(title_block\n\t\t(title "Fixture")\n\t\t(comment 1 "Test jig (setup B)")\n\t)\n'
    pcb.write_text(pcb.read_text().replace('\t(layers\n', tb + "\t(layers\n", 1))
    projects.apply(pro, projects.load_profile("pcbway-2layer"), None, ["board"], dry_run=False)
    text = pcb.read_text()
    assert '(comment 1 "Test jig (setup B)")' in text
    tree = sexpr.parse(text)
    assert len(sexpr.find_all(sexpr.find(tree, "setup"), "stackup")) == 1


def test_find_project(tmp_path):
    with pytest.raises(LibraryError, match="no KiCad project"):
        projects.find_project(str(tmp_path / "missing" / "x.kicad_pro"))
    (tmp_path / "empty").mkdir()
    with pytest.raises(LibraryError, match="holds 0"):
        projects.find_project(str(tmp_path / "empty"))
    (tmp_path / "notes.txt").write_text("hi")
    with pytest.raises(LibraryError, match="no KiCad project"):
        projects.find_project(str(tmp_path / "notes.txt"))
    pro = _new(tmp_path)
    assert projects.find_project(str(pro.parent)) == pro
    assert projects.find_project(str(pro.with_suffix(".kicad_pcb"))) == pro
    (pro.parent / "other.kicad_pro").write_text("{}")
    with pytest.raises(LibraryError, match="holds 2"):
        projects.find_project(str(pro.parent))


@pytest.mark.parametrize("profile", ["jlcpcb-2layer", "pcbway-4layer"])
def test_capture_save_load_roundtrip(tmp_path, profile):
    pro = _new(tmp_path, profile)
    projects.apply(pro, {"text_variables": {"COMPANY": "Acme", "REV": "B"}}, None, None, dry_run=False)
    cap = projects.capture(pro, "Captured One")
    assert cap["text_variables"] == {"COMPANY": "Acme", "REV": "B"} and cap["custom_rules"]
    saved = projects.save_profile(cap)
    assert projects.load_profile(saved["profile"]) == cap
    assert projects.load_profile(saved["path"]) == cap


def test_new_project_refuses_non_empty_target(tmp_path):
    prof = projects.load_profile("jlcpcb-2layer")
    target = tmp_path / "p"
    target.mkdir()
    (target / "notes.txt").write_text("mine")
    with pytest.raises(LibraryError, match="isn't empty"):
        projects.new_project(str(tmp_path), "p", prof, dry_run=False)
    assert [f.name for f in target.iterdir()] == ["notes.txt"]
    assert (target / "notes.txt").read_text() == "mine"
    with pytest.raises(LibraryError, match="project name"):
        projects.new_project(str(tmp_path), "../escape", prof, dry_run=False)
    (tmp_path / "empty").mkdir()
    res = projects.new_project(str(tmp_path), "empty", prof, dry_run=True)
    assert res["status"] == "dry_run" and not any((tmp_path / "empty").iterdir())
    assert projects.new_project(str(tmp_path), "empty", prof, dry_run=False)["status"] == "created"


def test_save_profile_overwrite_keeps_backup(tmp_path):
    prof = dict(projects.load_profile("jlcpcb-2layer"), name="Mine")
    path = projects.save_profile(prof)["path"]
    original = open(path, "rb").read()
    changed = dict(prof, rules=dict(prof["rules"], min_clearance=0.2))
    with pytest.raises(LibraryError, match="already exists"):
        projects.save_profile(changed)
    assert open(path, "rb").read() == original
    projects.save_profile(changed, overwrite=True)
    assert projects.load_profile("mine")["rules"]["min_clearance"] == 0.2
    bak = backup.backup_dir(projects.user_profile_dir().parent) / "profiles" / "mine.toml"
    assert bak.read_bytes() == original


def test_save_template_refuses_overwrite(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD_USER_TEMPLATE_DIR", str(tmp_path / "templates"))
    prof = dict(projects.load_profile("pcbway-2layer"), name="Fab")
    projects.save_template(prof, Config(), None, dry_run=False, overwrite=False)
    t = tmp_path / "templates" / "fab"
    original = (t / "fab.kicad_pro").read_bytes()
    changed = dict(prof, rules=dict(prof["rules"], min_clearance=0.3))
    with pytest.raises(LibraryError, match="already exists"):
        projects.save_template(changed, Config(), None, dry_run=False, overwrite=False)
    assert (t / "fab.kicad_pro").read_bytes() == original
    projects.save_template(changed, Config(), None, dry_run=False, overwrite=True)
    assert json.loads((t / "fab.kicad_pro").read_text())["board"]["design_settings"]["rules"]["min_clearance"] == 0.3
    bak = backup.backup_dir(tmp_path / "templates") / "fab" / "fab.kicad_pro"
    assert bak.read_bytes() == original


@pytest.mark.parametrize("name", BUILTINS)
def test_builtin_profile_new_project_captures_back(tmp_path, name):
    prof = projects.load_profile(name)
    pro = _new(tmp_path, name)
    cap = projects.capture(pro, "cap")
    assert cap["rules"] == pytest.approx(prof["rules"])
    for k, v in prof["board"].items():
        if k == "stackup":
            assert [d["type"] for d in cap["board"][k]] == [d["type"] for d in v]
            assert [d["thickness"] for d in cap["board"][k]] == pytest.approx([d["thickness"] for d in v])
        else:
            assert cap["board"][k] == pytest.approx(v) if isinstance(v, float) else cap["board"][k] == v, k
    assert projects.compare(pro, prof)["differences"] == []
