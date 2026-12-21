from pathlib import Path
from unittest.mock import MagicMock

import pytest
from ert.substitutions import Substitutions

from fmu.dataio._workflows._utils import (
    _get_ensemble_name,
    resolve_casepath,
    validate_casepath,
)


def test_get_ensemble_name_returns_runpath_leaf_inside_casepath(
    tmp_path: Path,
) -> None:
    casepath = tmp_path / "scratch/user/snakeoil"
    run_paths = MagicMock()
    run_paths.get_paths.return_value = [str(casepath / "realization-0/iter-0")]
    ensemble = MagicMock(iteration=0)

    assert _get_ensemble_name(ensemble, run_paths, casepath) == "iter-0"


def test_get_ensemble_name_defaults_to_iter0_without_ensemble_directory(
    tmp_path: Path,
) -> None:
    casepath = tmp_path / "scratch/user/snakeoil"
    run_paths = MagicMock()
    run_paths.get_paths.return_value = [str(casepath / "realization-0")]
    ensemble = MagicMock(iteration=0)

    assert _get_ensemble_name(ensemble, run_paths, casepath) == "iter-0"


def test_get_ensemble_name_supports_prediction_run(tmp_path: Path) -> None:
    casepath = tmp_path / "scratch/user/snakeoil"
    run_paths = MagicMock()
    run_paths.get_paths.return_value = [str(casepath / "realization-0/pred-dg3")]
    ensemble = MagicMock(iteration=0)

    assert _get_ensemble_name(ensemble, run_paths, casepath) == "pred-dg3"


def test_validate_casepath_returns_absolute_path() -> None:
    casepath = Path("/tmp/scratch/user/case")

    assert validate_casepath(casepath) == casepath


def test_validate_casepath_raises_for_relative_path() -> None:
    with pytest.raises(ValueError, match="'casepath' must be an absolute path"):
        validate_casepath(Path("relative/case"))


def test_validate_casepath_raises_for_unresolved_ert_variable() -> None:
    with pytest.raises(ValueError, match="Ert variable for casepath is not defined"):
        validate_casepath(Path("<SUMO_CASEPATH>"))


def test_resolve_casepath_uses_sumo_casepath_when_defined() -> None:
    run_paths = MagicMock()
    run_paths.substitutions = Substitutions(
        {"<SUMO_CASEPATH>": "/tmp/scratch/user/case"}
    )

    assert resolve_casepath(run_paths, legacy_casepath=None) == Path(
        "/tmp/scratch/user/case"
    )


def test_resolve_casepath_warns_when_legacy_casepath_is_provided() -> None:
    run_paths = MagicMock()
    run_paths.substitutions = Substitutions(
        {"<SUMO_CASEPATH>": "/tmp/scratch/user/case"}
    )

    with pytest.warns(FutureWarning, match="Providing the case path as argument"):
        resolved = resolve_casepath(run_paths, legacy_casepath="/tmp/legacy/case")

    assert resolved == Path("/tmp/scratch/user/case")


def test_resolve_casepath_uses_legacy_casepath_when_allowed() -> None:
    run_paths = MagicMock()
    run_paths.substitutions = Substitutions({})  # missing <SUMO_CASEPATH>

    assert resolve_casepath(run_paths, legacy_casepath="/tmp/legacy/case") == Path(
        "/tmp/legacy/case"
    )


def test_resolve_casepath_raises_when_sumo_required_but_missing() -> None:
    run_paths = MagicMock()
    run_paths.substitutions = Substitutions({})  # missing <SUMO_CASEPATH>

    with pytest.raises(ValueError, match="Missing required <SUMO_CASEPATH> definition"):
        resolve_casepath(
            run_paths,
            legacy_casepath="/tmp/legacy/case",
            require_sumo_casepath=True,
        )


def test_resolve_casepath_raises_when_no_casepath_is_available() -> None:
    run_paths = MagicMock()
    run_paths.substitutions = Substitutions({})  # missing <SUMO_CASEPATH>

    with pytest.raises(ValueError, match="The case path could not be resolved"):
        resolve_casepath(run_paths, legacy_casepath=None)


def test_resolve_casepath_resolves_nested_substitutions_regardless_of_order() -> None:
    run_paths = MagicMock()
    run_paths.substitutions = Substitutions(
        {
            "<SUMO_CASEPATH>": "<SCRATCH>/<USER>/case",
            "<SCRATCH>": "/tmp/scratch",
            "<USER>": "user",
        }
    )

    assert resolve_casepath(run_paths, legacy_casepath=None) == Path(
        "/tmp/scratch/user/case"
    )
