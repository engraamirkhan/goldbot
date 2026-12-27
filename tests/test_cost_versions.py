"""Finding COST-OF-RECORD-STALE (backlog 294, ADR 0064 point 1, ADR 0084 point 6): every published cost of record is
loadable by its version, so a refresh is a new file beside the pinned ones and a pinned line keeps its own version.
`arm_costs.yaml` and the default tables are not edited (sprint3000 content hash; ADR 0084 point 5)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
import yaml

from goldbot.research import arms
from goldbot.research import cost_versions as CV

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
COSTS = CONFIG / "arm_costs.yaml"
REPO = {"cor-2026-10-31.2": ("v1", "cost_of_record.yaml"),
        "cor-2026-12-02.1": ("v1", "cost_of_record_cor-2026-12-02.1.yaml"),
        "cor-2026-12-27.1": ("v1", "cost_of_record_cor-2026-12-27.1.yaml"),
        "cor-2026-11-15.5": ("v3", "cost_of_record_v3.yaml"),
        "cor-2026-11-15.6": ("v3", "cost_of_record_cor-2026-11-15.6.yaml")}


def test_every_published_table_in_config_is_found_by_version_with_its_basis():
    got = CV.published(CONFIG)
    for version, (basis, name) in REPO.items():
        assert got[version].basis == basis and got[version].path == CONFIG / name, version
    assert all(p.path.name.startswith("cost_of_record") for p in got.values())


def test_the_newest_version_per_basis_is_the_latest_measurement_window():
    assert CV.newest("v1", CONFIG).version == "cor-2026-12-27.1"
    assert CV.newest("v3", CONFIG).version == "cor-2026-11-15.6"
    assert CV.newest("v1", CONFIG).measured_until == pd.Timestamp("2026-12-16T22:00:00+00:00")


def _table(version: str, end: str, *, v3: bool = False) -> str:
    basis = "basis: fill_to_research_bar\n" if v3 else ""
    return f'version: {version}\n{basis}window_utc: ["2026-11-01T22:00:00+00:00", "{end}"]\ncells: {{}}\n'


def test_two_files_carrying_one_version_are_refused(tmp_path):
    """A version names one table, never two (ADR 0084 point 6: a refresh is .N+1 in a new file)."""
    (tmp_path / "cost_of_record.yaml").write_text(_table("cor-x.1", "2026-11-20T22:00:00+00:00"))
    (tmp_path / "cost_of_record_cor-x.1.yaml").write_text(_table("cor-x.1", "2026-11-27T22:00:00+00:00"))
    with pytest.raises(ValueError, match="cor-x.1"):
        CV.published(tmp_path)


def test_a_file_named_for_a_version_must_carry_it(tmp_path):
    (tmp_path / "cost_of_record_cor-x.2.yaml").write_text(_table("cor-x.1", "2026-11-20T22:00:00+00:00"))
    with pytest.raises(ValueError, match="cor-x.2"):
        CV.published(tmp_path)


def test_newest_ties_break_on_the_version_and_a_missing_basis_raises(tmp_path):
    (tmp_path / "cost_of_record.yaml").write_text(_table("cor-x.1", "2026-11-20T22:00:00+00:00"))
    (tmp_path / "cost_of_record_cor-x.2.yaml").write_text(_table("cor-x.2", "2026-11-20T22:00:00+00:00"))
    assert CV.newest("v1", tmp_path).version == "cor-x.2"
    with pytest.raises(LookupError, match="v3"):
        CV.newest("v3", tmp_path)


def test_a_version_tie_breaks_on_the_numeric_suffix_so_point_ten_beats_point_nine(tmp_path):
    """Quant F2 (2026-12-07): ".10" sorts before ".9" as a string; the suffix is an integer."""
    (tmp_path / "cost_of_record_cor-x.9.yaml").write_text(_table("cor-x.9", "2026-11-20T22:00:00+00:00"))
    (tmp_path / "cost_of_record_cor-x.10.yaml").write_text(_table("cor-x.10", "2026-11-20T22:00:00+00:00"))
    assert CV.newest("v1", tmp_path).version == "cor-x.10"
    assert CV.version_key("cor-x.10") > CV.version_key("cor-x.9")


def test_the_configured_consumers_resolve_the_tables_they_charge():
    """Every default consumer of a cost table is named with the file it reads (quant NO-GO F1, 2026-12-07)."""
    got = CV.consumers(CONFIG, discovery="config/cost_of_record_v3.yaml")
    assert got["arm_costs.yaml cost_of_record"] == CONFIG / "cost_of_record.yaml"
    assert got["arm_costs.yaml fill_to_bar_cost"] == CONFIG / "cost_of_record_v3.yaml"
    assert got["research.discovery.cost_of_record"] == CONFIG / "cost_of_record_v3.yaml"
    assert got["research.position COST_OF_RECORD"] == CONFIG / "cost_of_record.yaml"
    assert got["weekly_review COST_OF_RECORD"] == CONFIG / "cost_of_record.yaml"


def test_the_default_load_is_unchanged():
    """Nothing re-pinned: the unpinned load still carries the tables arm_costs.yaml names."""
    c = arms.load_costs(COSTS)
    assert c.of_record is not None and c.of_record.version == "cor-2026-10-31.2"
    assert c.fill_to_bar is not None and c.fill_to_bar.version == "cor-2026-11-15.5"
    assert yaml.safe_load(COSTS.read_text())["cost_of_record"] == "cost_of_record.yaml"


@pytest.mark.parametrize("version", sorted(REPO))
def test_every_published_version_can_be_pinned_from_the_default_cost_model(version: str):
    c = arms.load_costs(COSTS, version=version)
    c.check_pin(version)
    basis, name = REPO[version]
    want = yaml.safe_load((CONFIG / name).read_text())
    if basis == "v1":
        assert c.of_record is not None and c.of_record.version == version
        assert c.require_version(version).version == version
        assert c.fill_to_bar is not None and c.fill_to_bar.version == "cor-2026-11-15.5"   # the other basis: default
        hi = want["cells"]["icm"]["london"]["round_trip_ci90"][1]
        assert c.charged_round_trip_usd("icm", "london") == pytest.approx(max(0.23, hi))
    else:
        assert c.fill_to_bar is not None and c.fill_to_bar.version == version
        assert c.of_record is not None and c.of_record.version == "cor-2026-10-31.2"
        got = c.fill_to_bar_charge_usd("icm", "london", "stop", with_stress=False)
        assert got == pytest.approx(want["cells"]["icm"]["london"]["stop"]["charged_usd"], abs=1e-3)


def test_a_pinned_line_keeps_its_version_beside_a_newer_one():
    """The finding's acceptance: a newer version loads beside the pinned one, and each prices on its own table."""
    old = arms.load_costs(COSTS, version="cor-2026-10-31.2")
    new = arms.load_costs(COSTS, version="cor-2026-12-02.1")
    assert old.charged_round_trip_usd("icm", "asia") != new.charged_round_trip_usd("icm", "asia")
    with pytest.raises(ValueError, match="not the pinned"):
        new.require_version("cor-2026-10-31.2")


def test_an_unpublished_version_is_refused_before_any_bar_is_read():
    with pytest.raises(ValueError, match="cor-2099-01-01.1"):
        arms.load_costs(COSTS, version="cor-2099-01-01.1")


def test_the_backtest_cli_loads_the_pinned_version(monkeypatch):
    """scripts/run_arm_backtest.py --cost-version resolves the pin through load_costs(version=)."""
    text = (ROOT / "scripts" / "run_arm_backtest.py").read_text()
    assert "load_costs(Path(args.costs), version=args.cost_version)" in text
