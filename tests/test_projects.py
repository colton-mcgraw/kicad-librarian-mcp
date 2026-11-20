"""Project setup profiles."""

import json
import tomllib

import pytest

from kicad_librarian import projects, sexpr
from kicad_librarian.library import LibraryError


@pytest.fixture(autouse=True)
def user_cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD_LIBRARIAN_CONFIG", str(tmp_path / "cfg" / "config.toml"))
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "kicad"))


def test_builtin_profiles_load():
    names = {p["name"]: p for p in projects.list_profiles()}
    assert {"jlcpcb-2layer", "jlcpcb-4layer", "pcbway-2layer", "pcbway-4layer"} <= set(names)
    assert all("error" not in p for p in names.values())
    jlc4 = projects.load_profile("jlcpcb-4layer")
    assert jlc4["board"]["copper_layers"] == 4 and len(jlc4["board"]["stackup"]) == 3
    assert jlc4["rules"]["min_track_width"] == 0.09


def test_toml_roundtrip():
    for name in ("jlcpcb-4layer", "pcbway-2layer"):
        p = projects.load_profile(name)
        again = projects.validate_profile(tomllib.loads(projects.to_toml(p)))
        assert again == p


def test_validation_errors():
    with pytest.raises(LibraryError, match="unknown \\[rules\\] keys"):
        projects.validate_profile({"rules": {"min_clearence": 0.1}})
    with pytest.raises(LibraryError, match="drill must be smaller"):
        projects.validate_profile({"presets": {"vias": [[0.3, 0.4]]}})
    with pytest.raises(LibraryError, match="dielectric"):
        projects.validate_profile({"board": {"copper_layers": 4, "stackup": [{"thickness": 1.5}]}})


@pytest.mark.parametrize("name", ["jlcpcb-2layer", "jlcpcb-4layer", "pcbway-4layer"])
def test_new_project_matches_profile(tmp_path, name):
    prof = projects.load_profile(name)
    res = projects.new_project(str(tmp_path), "demo", prof, dry_run=False)
    pro = tmp_path / "demo" / "demo.kicad_pro"
    assert res["status"] == "created" and pro.exists()
    data = json.loads(pro.read_text())
    ds = data["board"]["design_settings"]
    assert ds["track_widths"][0] == 0.0 and ds["via_dimensions"][0]["diameter"] == 0.0
    assert ds["rules"]["min_clearance"] == prof["rules"]["min_clearance"]
    assert [c["name"] for c in data["net_settings"]["classes"]][:2] == ["Default", "Power"]
    pcb = (tmp_path / "demo" / "demo.kicad_pcb").read_text()
    tree = sexpr.parse(pcb)
    assert sexpr.head(tree) == "kicad_pcb"
    cu = [str(x[1]) for x in sexpr.find(tree, "layers")[1:] if str(x[1]).endswith(".Cu")]
    assert len(cu) == prof["board"]["copper_layers"]
    assert (tmp_path / "demo" / "demo.kicad_dru").read_text().startswith("(version 1)\n(rule")
    # a project made from a profile compares clean against it
    diff = projects.compare(pro, prof)
    assert diff["differences"] == [], diff["differences"]


def test_stackup_thickness_adds_up():
    for name in ("jlcpcb-2layer", "jlcpcb-4layer", "pcbway-4layer"):
        b = projects.load_profile(name)["board"]
        n = b["copper_layers"]
        cu = 2 * b["copper_outer_um"] / 1000 + (n - 2) * b.get("copper_inner_um", 35) / 1000
        total = cu + sum(d["thickness"] for d in projects.dielectrics(b)) + 2 * projects.MASK_T
        assert abs(total - b["thickness"]) < 0.03, (name, total)


def test_apply_and_capture(tmp_path):
    projects.new_project(str(tmp_path), "p", projects.load_profile("jlcpcb-2layer"), dry_run=False)
    pro = tmp_path / "p" / "p.kicad_pro"
    data = json.loads(pro.read_text())
    data["board"]["design_settings"]["teardrop_options"] = [{"td_onvia": True}]  # unrelated setting
    data["net_settings"]["netclass_patterns"].append({"netclass": "HS", "pattern": "USB_*"})
    pro.write_text(json.dumps(data))

    pcbway = projects.load_profile("pcbway-2layer")
    before = projects.compare(pro, pcbway)
    assert any(d["setting"] == "rules.min_clearance" for d in before["differences"])

    dry = projects.apply(pro, pcbway, None, None, dry_run=True)
    assert dry["status"] == "dry_run" and json.loads(pro.read_text()) == data

    res = projects.apply(pro, pcbway, None, None, dry_run=False)
    assert res["status"] == "applied" and not res["skipped"]
    after = json.loads(pro.read_text())
    assert after["board"]["design_settings"]["teardrop_options"] == [{"td_onvia": True}]
    assert {"netclass": "HS", "pattern": "USB_*"} in after["net_settings"]["netclass_patterns"]
    assert projects.compare(pro, pcbway)["differences"] == []
    assert "0.41mm" in (tmp_path / "p" / "p.kicad_dru").read_text()
    assert list((tmp_path / "p" / ".librarian-backups").rglob("p.kicad_pro"))

    cap = projects.capture(pro, "mine")
    assert cap["rules"]["min_clearance"] == pcbway["rules"]["min_clearance"]
    assert cap["board"]["copper_layers"] == 2 and cap["board"]["finish"] == "HAL lead-free"


def test_layer_count_mismatch_is_skipped(tmp_path):
    projects.new_project(str(tmp_path), "p", projects.load_profile("jlcpcb-2layer"), dry_run=False)
    pro = tmp_path / "p" / "p.kicad_pro"
    pcb_before = pro.with_suffix(".kicad_pcb").read_text()
    res = projects.apply(pro, projects.load_profile("jlcpcb-4layer"), None, None, dry_run=False)
    assert any("copper layers" in s for s in res["skipped"])
    assert pro.with_suffix(".kicad_pcb").read_text() == pcb_before
    assert json.loads(pro.read_text())["board"]["design_settings"]["rules"]["min_track_width"] == 0.09


def test_open_project_is_not_written(tmp_path, monkeypatch):
    projects.new_project(str(tmp_path), "p", projects.load_profile("jlcpcb-2layer"), dry_run=False)
    pro = tmp_path / "p" / "p.kicad_pro"
    (tmp_path / "p" / "~p.kicad_pcb.lck").write_text("")
    monkeypatch.setattr(projects, "_open_board_for", lambda pro: None)
    before = pro.read_text()
    res = projects.apply(pro, projects.load_profile("pcbway-2layer"), None, None, dry_run=False)
    assert res["status"] == "project_open" and "rules" in res["skipped"]
    assert pro.read_text() == before


def test_open_project_text_variables_go_live(tmp_path, monkeypatch):
    projects.new_project(str(tmp_path), "p", projects.load_profile("jlcpcb-2layer"), dry_run=False)
    pro = tmp_path / "p" / "p.kicad_pro"
    (tmp_path / "p" / "~p.kicad_pro.lck").write_text("")
    calls = []

    class V:
        major = 10

    class K:
        def get_version(self):
            return V()

    monkeypatch.setattr(projects, "_open_board_for", lambda pro: (K(), "board"))
    monkeypatch.setitem(projects.IPC_HANDLERS, "text_variables",
                        (10, lambda k, b, prof: calls.append(prof["text_variables"]) or "live"))
    prof = dict(projects.load_profile("jlcpcb-2layer"), text_variables={"COMPANY": "Acme"})
    res = projects.apply(pro, prof, None, None, dry_run=False)
    assert res["applied"] == ["live"] and calls == [{"COMPANY": "Acme"}]
    assert "rules" in res["skipped"] and "text_variables" not in res["skipped"]


def test_save_profile_and_template(tmp_path, monkeypatch):
    from kicad_librarian.config import Config
    prof = dict(projects.load_profile("jlcpcb-2layer"), name="My JLC")
    saved = projects.save_profile(prof)
    assert saved["profile"] == "my-jlc"
    assert projects.load_profile("my-jlc")["rules"] == prof["rules"]
    with pytest.raises(LibraryError, match="already exists"):
        projects.save_profile(prof)
    monkeypatch.setenv("KICAD_USER_TEMPLATE_DIR", str(tmp_path / "templates"))
    res = projects.save_template(prof, Config(), None, dry_run=False, overwrite=False)
    t = tmp_path / "templates" / "my-jlc"
    assert res["status"] == "created" and (t / "meta" / "info.html").exists()
    assert (t / "my-jlc.kicad_pro").exists() and (t / "my-jlc.kicad_pcb").exists()
