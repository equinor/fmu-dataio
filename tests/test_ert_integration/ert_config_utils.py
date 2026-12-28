from __future__ import annotations

import os
import sys
import warnings
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING, TextIO
from unittest.mock import patch

import ert.__main__
import pandas as pd
from ert.config import ErtConfig
from ert.plugins import get_site_plugins
from ert.runpaths import Runpaths
from ert.storage import open_storage

from fmu.dataio._workflows.case.main import WfExportCaseMetadata
from fmu.dataio._workflows.fmu_pre_sim.main import WfFmuPreSimulation

if TYPE_CHECKING:
    from ert.run_models.event import WorkflowEvent


def remove_sumo_casepath_definition(ert_config_path: Path) -> None:
    ert_config_path.write_text(
        ert_config_path.read_text().replace(
            "DEFINE <SUMO_CASEPATH>  <SCRATCH>/<USER>/<CASE_DIR>", ""
        )
    )


def add_design_matrix(ert_config_path: Path) -> None:
    design_df = pd.DataFrame(
        {
            "REAL": [0, 1, 2],
            "design_a": [1, 2, 3],
            "design_b": [4, 5, 6],
            "design_c": [7, 8, 9],
        },
    )
    design_excel = "design.xlsx"
    design_df.to_excel(
        ert_config_path.parent / design_excel,
        index=False,
        sheet_name="DesignSheet",
    )

    with open(ert_config_path, "a") as f:
        f.writelines([f"DESIGN_MATRIX {design_excel}\n"])


def add_globvar_parameters(ert_config_path: Path) -> None:
    globvar_dist = "globvars.dist"

    with open(ert_config_path.parent / globvar_dist, "w") as f:
        f.writelines(
            [
                "globvar_a LOGUNIF  0.1 10\n",
                "globvar_b UNIFORM  -1   1\n",
                "globvar_c CONST    1050.0\n",
            ]
        )

    with open(ert_config_path, "a") as f:
        f.writelines([f"GEN_KW GLOBVAR {globvar_dist}\n"])


def add_multregt_parameters(ert_config_path: Path) -> None:
    multregt_dist = "multregt.dist"

    with open(ert_config_path.parent / multregt_dist, "w") as f:
        f.writelines(
            [
                "multregt_a LOGUNIF  1E-6  1\n",
                "multregt_b LOGUNIF  1E-6  1E-1\n",
                "multregt_c LOGUNIF  1E-6  1E-2\n",
            ]
        )

    with open(ert_config_path, "a", encoding="utf-8") as f:
        f.writelines([f"GEN_KW MULTREGT {multregt_dist}\n"])


def add_create_case_workflow(
    ert_config_path: Path,
    casepath: str = "",
    sumo: bool = False,
    extra_args: str = "",
) -> None:
    workflow_args = [casepath]
    if sumo:
        workflow_args.append("'--sumo'")
    if extra_args:
        workflow_args.append(extra_args)

    with open(ert_config_path, "a", encoding="utf-8") as f:
        f.write(
            "HOOK_WORKFLOW_JOB xhook_create_case_metadata "
            f"WF_CREATE_CASE_METADATA {' '.join(workflow_args)} PRE_SIMULATION\n"
        )


def add_fmu_pre_sim_workflow(
    ert_config_path: Path,
) -> None:
    with open(ert_config_path, "a", encoding="utf-8") as f:
        f.write(
            "HOOK_WORKFLOW_JOB xhook_wf_fmu_pre_sim "
            "WF_FMU_PRE_SIMULATION PRE_SIMULATION\n"
        )


def add_copy_preprocessed_workflow(
    ert_config_path: Path,
    inpath: str = "../../share/preprocessed",
    extra_args: str = "",
    legacy_arguments: tuple[str, str] | None = None,
) -> None:
    workflow_args = inpath
    if legacy_arguments:
        casepath, config_path = legacy_arguments
        workflow_args = f"{casepath} {config_path} {inpath}"

    with open(ert_config_path, "a") as f:
        f.write(
            f"HOOK_WORKFLOW_JOB xhook_copy_preprocessed WF_COPY_PREPROCESSED_DATAIO "
            f"{workflow_args} {extra_args} PRE_SIMULATION\n"
        )


def add_export_a_surface_forward_model(
    project_path: Path, ert_config_path: Path
) -> None:
    with open(ert_config_path, "a") as f:
        f.writelines(
            [
                "INSTALL_JOB EXPORT_A_SURFACE ../bin/jobs/EXPORT_A_SURFACE\n"
                f"FORWARD_MODEL EXPORT_A_SURFACE(<PROJECT_PATH>={project_path})\n"
            ]
        )


def add_observation_config(ert_config_path: Path) -> None:
    with open(ert_config_path, "a") as f:
        f.write("OBS_CONFIG observations\n")


def add_rft_observations(ert_config_path: Path) -> None:
    obs_config = dedent(
        """
        RFT_OBSERVATION rft_obs
        {
            WELL=R_A6;
            DATE=2018-01-01;
            PROPERTY=PRESSURE;
            VALUE=3800;
            ERROR=30.5;
            TVD=8400;
            EAST=9500;
            NORTH=10500.5;
            ZONE=ZONE1;
        };
        """
    )

    with open(ert_config_path.parent / "observations", "a") as f:
        f.write(obs_config)


def add_summary_observations(ert_config_path: Path) -> None:
    obs_config = dedent(
        """
        SUMMARY_OBSERVATION FOPR_1
        {
        VALUE      = 0.9;
        ERROR      = 0.05;
        DATE       = 2020-01-01;
        KEY        = FOPR;
        };
        SUMMARY_OBSERVATION FGPT_1
        {
        VALUE      = 100.5;
        ERROR      = 10;
        DATE       = 2025-01-01;
        KEY        = FGPT;
        };
        """
    )
    with open(ert_config_path.parent / "observations", "a") as f:
        f.write(obs_config)


def add_breakthrough_observations(ert_config_path: Path) -> None:
    obs_config = dedent(
        """
        BREAKTHROUGH_OBSERVATION FOPR_1
        {
        KEY       = FOPR;
        DATE      = 2020-01-01;
        THRESHOLD = 0.5;
        ERROR     = 0.05;
        };
        BREAKTHROUGH_OBSERVATION FGPT_1
        {
        KEY       = FGPT;
        DATE      = 2025-01-01;
        THRESHOLD = 50.0;
        ERROR     = 10;
        };
        """
    )
    with open(ert_config_path.parent / "observations", "a") as f:
        f.write(obs_config)


def add_seismic_observations(ert_config_path: Path) -> None:
    observation_file = ert_config_path.parent / "seismic_observations.csv"
    observation_file.write_text(
        "X_UTME,Y_UTMN,OBS,OBS_ERROR\n"
        "456000.0,6789000.0,0.42,0.05\n"
        "456100.0,6789100.0,0.84,0.10\n",
        encoding="utf-8",
    )
    obs_config = dedent(
        f"""
        SEISMIC_OBSERVATION seismic_amplitude
        {{
            OBS_FILE={observation_file.name};
        }};
        """
    )
    with open(ert_config_path.parent / "observations", "a") as f:
        f.write(obs_config)


def _print_warning_to_stderr(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: TextIO | None = None,
    line: str | None = None,
) -> None:
    sys.stderr.write(warnings.formatwarning(message, category, filename, lineno, line))


def run_ert(ert_config_path: Path) -> None:
    """Runs Ert on the config in test_run mode.

    Warnings are printed to stderr, as in a standalone Ert process, rather than
    recorded by pytest.
    """
    with (
        patch(
            "sys.argv",
            ["ert", "test_run", str(ert_config_path), "--disable-monitoring"],
        ),
        patch("warnings.showwarning", _print_warning_to_stderr),
    ):
        ert.__main__.main()


def last_workflow_job_run(ert_config_path: Path, job_name: str) -> WorkflowEvent:
    """The last run of a workflow job, as recorded in the Ert storage."""
    from ert.run_models.event import WorkflowEvent

    with open_storage(ert_config_path.parent / "storage", mode="r") as storage:
        runs = sorted(
            (
                event
                for experiment in storage.experiments
                if experiment.workflow_events_path.exists()
                for line in experiment.workflow_events_path.read_text().splitlines()
                if (event := WorkflowEvent.model_validate_json(line)).job_name
                == job_name
            ),
            key=lambda event: event.timestamp,
        )
    assert runs, f"Ert did not run the workflow job {job_name}"
    return runs[-1]


def run_case_metadata_job(
    ert_config_path: Path, args: list[str], with_ert_env: bool = False
) -> None:
    """Runs the WF_CREATE_CASE_METADATA job in this process, on the latest ensemble
    in the Ert storage."""
    _run_workflow_job(ert_config_path, WfExportCaseMetadata(), args, with_ert_env)


def run_fmu_pre_sim_job(ert_config_path: Path, with_ert_env: bool = False) -> None:
    """Runs the WF_FMU_PRE_SIMULATION job in this process, on the latest ensemble
    in the Ert storage."""
    _run_workflow_job(ert_config_path, WfFmuPreSimulation(), None, with_ert_env)


def _run_workflow_job(
    ert_config_path: Path,
    workflow_job: WfExportCaseMetadata | WfFmuPreSimulation,
    args: list[str] | None,
    with_ert_env: bool,
) -> None:
    ert_config = ErtConfig.with_plugins(get_site_plugins()).from_file(
        str(ert_config_path)
    )
    storage_path = ert_config_path.parent / ert_config.ens_path
    with open_storage(storage_path, mode="r") as storage:
        ensemble = max(storage.ensembles, key=lambda ens: ens.started_at)
        ert_env = (
            {
                "_ERT_EXPERIMENT_ID": str(ensemble.experiment_id),
                "_ERT_ENSEMBLE_ID": str(ensemble.id),
                "_ERT_SIMULATION_MODE": "test_run",
            }
            if with_ert_env
            else {}
        )
        with patch.dict(os.environ, ert_env):
            run_paths = Runpaths.from_config(ert_config)
            if isinstance(workflow_job, WfFmuPreSimulation):
                workflow_job.run(ensemble, run_paths)
            else:
                workflow_job.run(args or [], ensemble, run_paths)
