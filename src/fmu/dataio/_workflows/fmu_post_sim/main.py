"""Upload linked observations and responses via an Ert POST_SIMULATION workflow.

This script is intended to be run through an Ert HOOK POST_SIMULATION workflow.
"""

from __future__ import annotations

import logging
import os
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING

import ert

from fmu.dataio._export import ExportConfig
from fmu.dataio._interfaces import SumoUploaderInterface
from fmu.dataio._metadata import generate_metadata
from fmu.dataio._runcontext import RunContext
from fmu.datamodels.common.enums import Classification
from fmu.datamodels.fmu_results.enums import Content, FMUContext
from fmu.datamodels.standard_results.enums import (
    ErtObservations,
    StandardResultName,
)
from fmu.settings import get_fmu_directory

from .._utils import validate_casepath
from ._config import PostSimulationConfig
from ._observation import ObservationType, get_ert_observations_table
from ._responses import get_ert_responses_table
from .fetch_simulation_results import _get_matched_observations_and_responses

if TYPE_CHECKING:
    import polars as pl
    from ert.runpaths import Runpaths as ErtRunpaths
    from ert.storage import Ensemble as ErtEnsemble


logger = logging.getLogger(__name__)


# This documentation is compiled into ert's internal docs
DESCRIPTION = (
    "FMU ECOSYSTEM is responsible for adding this POST_SIMULATION workflow to the Ert "
    "config. Users should not configure it themselves."
)


def _get_ensemble_name(
    ensemble: ErtEnsemble,
    run_paths: ErtRunpaths,
    casepath: Path,
) -> str:
    """Use the ensemble runpath directory, or iter-0 without an ensemble directory."""
    runpath = Path(
        run_paths.get_paths(realizations=[0], iteration=ensemble.iteration)[0]
    )
    return runpath.name if runpath.parent != casepath else "iter-0"


def _observation_export_info(
    obs_type: ObservationType,
) -> tuple[StandardResultName, list[str]]:
    """Return the standard result and index columns for an observation type."""
    if obs_type == ObservationType.summary:
        return (
            StandardResultName.observations_summary,
            ErtObservations.SummaryColumns.index_columns(),
        )
    if obs_type == ObservationType.rft:
        return (
            StandardResultName.observations_rft,
            ErtObservations.RftColumns.index_columns(),
        )
    if obs_type == ObservationType.breakthrough:
        return (
            StandardResultName.observations_breakthrough,
            ErtObservations.BreakthroughColumns.index_columns(),
        )
    if obs_type == ObservationType.seismic:
        return (
            StandardResultName.observations_seismic,
            ErtObservations.SeismicColumns.index_columns(),
        )
    raise ValueError(f"Unsupported post-simulation observation type: {obs_type}")


def _queue_ert_observations(
    ensemble: ErtEnsemble,
    ensemble_name: str,
    workflow_config: PostSimulationConfig,
    sumo_uploader: SumoUploaderInterface,
    obs_type: ObservationType,
    observations: pl.DataFrame,
) -> None:
    """Queue an observation table independently of the case workflow."""
    standard_result, index_columns = _observation_export_info(obs_type)

    table = get_ert_observations_table(observations, obs_type, ensemble.name)
    if table is None:
        return
    export_config = (
        ExportConfig.builder()
        .content(Content.observations)
        .access(Classification.internal, rep_include=False)
        .table_config(table_index=index_columns)
        .file_config(name=standard_result.value)
        .global_config(workflow_config.global_config)
        .run_context(
            fmu_context=FMUContext.ensemble,
            ensemble_name=ensemble_name,
            casepath=workflow_config.casepath,
        )
        .flags(is_observation=True)
        .standard_result(standard_result)
        .build()
    )
    metadata = generate_metadata(export_config, table)
    sumo_uploader.queue_table(table, metadata)


def _queue_ert_obs_summary_responses(
    responses: pl.DataFrame,
    ensemble_name: str,
    workflow_config: PostSimulationConfig,
    sumo_uploader: SumoUploaderInterface,
) -> None:
    """Queue the summary response table with all realizations."""
    table = get_ert_responses_table(responses, ObservationType.summary)
    if table is None:
        return

    standard_result = StandardResultName.responses_summary
    export_config = (
        ExportConfig.builder()
        .content(Content.simulationtimeseries)
        .access(Classification.internal, rep_include=False)
        .table_config(table_index=["realization", "response_key", "time"])
        .file_config(name=standard_result.value)
        .global_config(workflow_config.global_config)
        .run_context(
            fmu_context=FMUContext.ensemble,
            ensemble_name=ensemble_name,
            casepath=workflow_config.casepath,
        )
        .standard_result(standard_result)
        .build()
    )
    metadata = generate_metadata(export_config, table)
    sumo_uploader.queue_table(table, metadata)


def _queue_ert_responses_rft(
    responses: pl.DataFrame,
    ensemble_name: str,
    workflow_config: PostSimulationConfig,
    sumo_uploader: SumoUploaderInterface,
) -> None:
    """Queue the RFT response table with all realizations."""
    table = get_ert_responses_table(responses, ObservationType.rft)
    if table is None:
        return

    standard_result = StandardResultName.responses_rft
    export_config = (
        ExportConfig.builder()
        .content(Content.rft)
        .access(Classification.internal, rep_include=False)
        .table_config(table_index=["realization", "observation_id"])
        .file_config(name=standard_result.value)
        .global_config(workflow_config.global_config)
        .run_context(
            fmu_context=FMUContext.ensemble,
            ensemble_name=ensemble_name,
            casepath=workflow_config.casepath,
        )
        .standard_result(standard_result)
        .build()
    )
    metadata = generate_metadata(export_config, table)
    sumo_uploader.queue_table(table, metadata)


def _queue_ert_obs_breakthrough_responses(
    ensemble: ErtEnsemble,
    ensemble_name: str,
    workflow_config: PostSimulationConfig,
    sumo_uploader: SumoUploaderInterface,
) -> None:
    """Export breakthrough responses using fmu-dataio."""
    # TODO: Breakthrough responses are temporarily excluded from Sumo upload.


def _queue_ert_obs_seismic_responses(
    ensemble: ErtEnsemble,
    ensemble_name: str,
    workflow_config: PostSimulationConfig,
    sumo_uploader: SumoUploaderInterface,
) -> None:
    """Export seismic responses using fmu-dataio."""
    # TODO: Seismic responses are temporarily excluded from Sumo upload.


def _upload_ert_observations_responses(
    workflow_config: PostSimulationConfig,
    sumo_uploader: SumoUploaderInterface,
) -> None:
    """Upload linked observations and responses from the completed ensemble."""
    ensemble = workflow_config.ensemble
    ensemble_name = _get_ensemble_name(
        ensemble, workflow_config.run_paths, workflow_config.casepath
    )

    responses_by_type = {}
    for obs_type in (
        ObservationType.summary,
        ObservationType.rft,
        ObservationType.breakthrough,
        ObservationType.seismic,
    ):
        observations, responses = _get_matched_observations_and_responses(
            ensemble, obs_type
        )
        responses_by_type[obs_type] = responses
        _queue_ert_observations(
            ensemble,
            ensemble_name,
            workflow_config,
            sumo_uploader,
            obs_type,
            observations,
        )

    # Stage every response technology; missing or empty ones stage nothing.
    _queue_ert_obs_summary_responses(
        responses_by_type[ObservationType.summary],
        ensemble_name,
        workflow_config,
        sumo_uploader,
    )
    _queue_ert_responses_rft(
        responses_by_type[ObservationType.rft],
        ensemble_name,
        workflow_config,
        sumo_uploader,
    )
    _queue_ert_obs_breakthrough_responses(
        ensemble, ensemble_name, workflow_config, sumo_uploader
    )
    _queue_ert_obs_seismic_responses(
        ensemble, ensemble_name, workflow_config, sumo_uploader
    )

    sumo_uploader.upload()


class WfFmuPostSimulation(ert.ErtScript):
    """Upload a finished ensemble's observations and responses to Sumo.

    Ert runs this after the ensemble's simulations complete and passes in that
    ensemble. We read its local storage and link responses using observation IDs.
    """

    stop_on_fail = False

    def run(
        self,
        ensemble: ErtEnsemble,
        run_paths: ErtRunpaths,
    ) -> None:
        """Read and upload the finished ensemble's linked observations and responses."""
        if os.getenv("FMU_SUMO_NO_UPLOAD") == "1":
            logger.info("Skipping post-simulation workflow: FMU_SUMO_NO_UPLOAD=1")
            return

        sumo_casepath = (
            run_paths.substitutions.substitute("<SUMO_CASEPATH>")
            if "<SUMO_CASEPATH>" in run_paths.substitutions
            else None
        )
        if not sumo_casepath:
            raise ValueError("Define <SUMO_CASEPATH> in the Ert config")

        casepath = validate_casepath(Path(sumo_casepath))

        # The case must already be registered by the PRE_SIMULATION hook, because
        # we reuse its uuid to upload into the same Sumo case.
        case_metadata = RunContext(
            casepath_proposed=casepath, fmu_context=FMUContext.ensemble
        ).case_metadata
        if case_metadata is None:
            raise ValueError(f"Missing case metadata for the given case {casepath}")

        try:
            fmu_dir = get_fmu_directory(casepath)
        except FileNotFoundError:
            fmu_dir = None

        # Resolve casepath + global config
        cfg = PostSimulationConfig.build_postsim_config(
            run_paths, ensemble, casepath, fmu_dir
        )

        # Attach to the existing Sumo case via its uuid instead of creating a new one.
        sumo_uploader = SumoUploaderInterface(
            env=os.environ.get("SUMO_ENV", "prod"),
            case_uuid=str(case_metadata.fmu.case.uuid),
        )

        _upload_ert_observations_responses(
            workflow_config=cfg,
            sumo_uploader=sumo_uploader,
        )


@ert.plugin(name="fmu_dataio")
def ertscript_workflow(config: ert.WorkflowConfigs) -> None:
    """Hook the post-simulation workflow into ERT."""
    try:
        match = import_module("ert.storage.match")
    except ModuleNotFoundError as err:
        if err.name != "ert.storage.match":
            raise
        logger.warning(
            "WF_FMU_POST_SIMULATION is unavailable: ERT's matching API is missing."
        )
        return

    required_names = ("MatchConfig", "RFTConfig", "matching_strategy")
    has_required_names = all(
        callable(getattr(match, name, None)) for name in required_names
    )
    if not has_required_names or not callable(
        getattr(getattr(match, "RFTConfig", None), "is_zone_valid", None)
    ):
        logger.warning(
            "WF_FMU_POST_SIMULATION is unavailable: ERT's matching API is incomplete."
        )
        return

    config.add_workflow(
        WfFmuPostSimulation,
        "WF_FMU_POST_SIMULATION",
        description=DESCRIPTION,
        category="export",
    )
