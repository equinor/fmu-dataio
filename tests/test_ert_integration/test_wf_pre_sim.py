from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

from .ert_config_utils import add_fmu_pre_sim_workflow, run_ert, run_fmu_pre_sim_job

if TYPE_CHECKING:
    from pytest import MonkeyPatch


def test_fmu_pre_simulation_workflow_runs_successfully(
    fmu_snakeoil_project: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setenv("FMU_SUMO_NO_UPLOAD", "1")
    ert_model_path = fmu_snakeoil_project / "ert/model"
    monkeypatch.chdir(ert_model_path)
    ert_config_path = ert_model_path / "snakeoil.ert"
    add_fmu_pre_sim_workflow(ert_config_path)

    run_ert(ert_config_path)

    fmu_case_yml = (
        fmu_snakeoil_project / "scratch/user/snakeoil/share/metadata/fmu_case.yml"
    )
    assert fmu_case_yml.exists()


def test_fmu_pre_simulation_workflow_uploads_case_to_sumo(
    fmu_snakeoil_project: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.delenv("FMU_SUMO_NO_UPLOAD", raising=False)
    ert_model_path = fmu_snakeoil_project / "ert/model"
    monkeypatch.chdir(ert_model_path)
    ert_config_path = ert_model_path / "snakeoil.ert"
    fmu_case_yml = (
        fmu_snakeoil_project / "scratch/user/snakeoil/share/metadata/fmu_case.yml"
    )

    run_ert(ert_config_path)
    assert not fmu_case_yml.exists()
    with patch(
        "fmu.dataio._workflows.fmu_pre_sim.main.SumoUploaderInterface"
    ) as uploader_interface:
        run_fmu_pre_sim_job(ert_config_path, with_ert_env=True)

    assert fmu_case_yml.is_file()
    uploader_interface.from_new_case.assert_called_once_with(fmu_case_yml)
    uploader_interface.from_new_case.return_value.upload.assert_called_once()


def test_fmu_pre_simulation_workflow_can_disable_sumo(
    fmu_snakeoil_project: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setenv("FMU_SUMO_NO_UPLOAD", "1")
    ert_model_path = fmu_snakeoil_project / "ert/model"
    monkeypatch.chdir(ert_model_path)
    ert_config_path = ert_model_path / "snakeoil.ert"

    run_ert(ert_config_path)
    with patch(
        "fmu.dataio._workflows.fmu_pre_sim.main.SumoUploaderInterface"
    ) as uploader_interface:
        run_fmu_pre_sim_job(ert_config_path)

    uploader_interface.from_new_case.assert_not_called()
    fmu_case_yml = (
        fmu_snakeoil_project / "scratch/user/snakeoil/share/metadata/fmu_case.yml"
    )
    assert fmu_case_yml.exists()
