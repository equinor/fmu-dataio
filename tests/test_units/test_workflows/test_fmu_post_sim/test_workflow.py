"""Test the post-simulation workflow that uploads observations and responses."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, call, patch

import pyarrow as pa
import pytest
from fmu.datamodels.standard_results.ert_responses_rft import ErtResponsesRftSchema
from fmu.datamodels.standard_results.ert_responses_summary import (
    ErtResponsesSummarySchema,
)

from fmu.dataio._workflows.fmu_post_sim._config import PostSimulationConfig
from fmu.dataio._workflows.fmu_post_sim._observation import ObservationType
from fmu.dataio._workflows.fmu_post_sim.main import (
    WfFmuPostSimulation,
    _get_ensemble_name,
    _queue_ert_obs_summary_responses,
    _queue_ert_observations,
    _queue_ert_responses_rft,
    _upload_ert_observations_responses,
)

if TYPE_CHECKING:
    from fmu.datamodels.fmu_results.global_configuration import GlobalConfiguration


@pytest.fixture
def workflow_config(
    runpath_prehook: Path,
    mock_global_config_validated: GlobalConfiguration,
) -> PostSimulationConfig:
    """Create a mock PostSimulationConfig."""
    return PostSimulationConfig(
        casepath=runpath_prehook,
        global_config=mock_global_config_validated,
    )


def _observations_table(obs_type: ObservationType) -> pa.Table:
    """An observation table as get_ert_observations_table returns it."""
    if obs_type == ObservationType.summary:
        return pa.table(
            {
                "observation_id": ["0123456789abcdef"],
                "response_key": ["FOPR"],
                "time": [datetime(2020, 1, 1)],
                "observation_value": [0.9],
                "observation_error": [0.05],
            }
        )
    return pa.table(
        {
            "observation_id": ["0123456789abcdef"],
            "response_key": ["R_A6:2018-01-01:PRESSURE"],
            "property": ["PRESSURE"],
            "well": ["R_A6"],
            "date": ["2018-01-01"],
            "observation_value": [3800.0],
            "observation_error": [30.5],
            "east": [9500.0],
            "north": [10500.5],
            "tvd": [8400.0],
            "zone": ["ZONE1"],
        }
    )


def _responses_table(response_type: ObservationType) -> pa.Table:
    """A response table as get_ert_responses_table returns it."""
    responses = {
        "observation_id": ["0123456789abcdef", "0123456789abcdef"],
        "realization": [0, 2],
        "response_key": ["FOPR", "FOPR"],
        "response_value": [1.0, 2.0],
        "status": ["active", "active"],
    }
    if response_type == ObservationType.rft:
        responses["response_key"] = ["R_A6:2018-01-01:PRESSURE"] * 2
        responses["well_connection_cell"] = [[1, 2, 3], [1, 2, 3]]
    return pa.table(responses)


@pytest.mark.parametrize(
    "runpath, expected",
    [
        ("realization-0/iter-2", "iter-2"),
        ("realization-0/pred-dg3", "pred-dg3"),
        ("realization-0", "iter-0"),
    ],
)
def test_get_ensemble_name(tmp_path: Path, runpath: str, expected: str) -> None:
    """The runpath directory names the ensemble, with iter-0 as the fallback."""
    casepath = tmp_path / "scratch/user/snakeoil"
    ensemble = MagicMock()
    ensemble.iteration = 0
    run_paths = MagicMock()
    run_paths.get_paths.return_value = [str(casepath / runpath)]

    assert _get_ensemble_name(ensemble, run_paths, casepath) == expected


@pytest.mark.parametrize(
    "obs_type, expected_index",
    [
        (ObservationType.summary, ["response_key", "time"]),
        (ObservationType.rft, ["response_key", "property", "well", "date", "zone"]),
    ],
)
def test_queue_ert_observations_queues_standard_result(
    obs_type: ObservationType,
    expected_index: list[str],
    workflow_config: PostSimulationConfig,
) -> None:
    """Observations are queued with observation standard-result metadata."""
    ensemble = MagicMock()
    sumo_uploader = MagicMock()
    fake_table = _observations_table(obs_type)

    with patch(
        "fmu.dataio._workflows.fmu_post_sim.main.get_ert_observations_table",
        return_value=fake_table,
    ) as get_table:
        _queue_ert_observations(
            ensemble, "iter-0", workflow_config, sumo_uploader, obs_type
        )

    get_table.assert_called_once_with(ensemble, obs_type)
    queued_table, metadata = sumo_uploader.queue_table.call_args.args
    assert queued_table == fake_table
    assert metadata["data"]["content"] == "observations"
    assert metadata["data"]["is_observation"] is True
    assert metadata["data"]["standard_result"]["name"] == f"observations_{obs_type}"
    assert metadata["data"]["table_index"] == expected_index
    assert metadata["fmu"]["ensemble"]["name"] == "iter-0"


def test_queue_ert_observations_does_nothing_when_table_is_none(
    workflow_config: PostSimulationConfig,
) -> None:
    """When get_ert_observations_table returns None queue_table is not called."""
    sumo_uploader = MagicMock()

    with patch(
        "fmu.dataio._workflows.fmu_post_sim.main.get_ert_observations_table",
        return_value=None,
    ):
        _queue_ert_observations(
            MagicMock(), "iter-0", workflow_config, sumo_uploader, ObservationType.rft
        )

    sumo_uploader.queue_table.assert_not_called()


def test_queue_ert_observations_rejects_unsupported_type(
    workflow_config: PostSimulationConfig,
) -> None:
    """Observation types the workflow does not upload are rejected."""
    sumo_uploader = MagicMock()

    with pytest.raises(
        ValueError, match="Unsupported post-simulation observation type: seismic"
    ):
        _queue_ert_observations(
            MagicMock(),
            "iter-0",
            workflow_config,
            sumo_uploader,
            ObservationType.seismic,
        )

    sumo_uploader.queue_table.assert_not_called()


@pytest.mark.parametrize(
    "queue_responses, response_type, content, schema_version",
    [
        (
            _queue_ert_obs_summary_responses,
            ObservationType.summary,
            "simulationtimeseries",
            ErtResponsesSummarySchema.VERSION,
        ),
        (
            _queue_ert_responses_rft,
            ObservationType.rft,
            "rft",
            ErtResponsesRftSchema.VERSION,
        ),
    ],
)
def test_queue_ert_responses_queues_all_realizations_as_standard_result(
    queue_responses: Callable[..., None],
    response_type: ObservationType,
    content: str,
    schema_version: str,
    workflow_config: PostSimulationConfig,
) -> None:
    """Responses are queued as one table of all realizations with metadata."""
    ensemble = MagicMock()
    sumo_uploader = MagicMock()
    fake_table = _responses_table(response_type)

    with patch(
        "fmu.dataio._workflows.fmu_post_sim.main.get_ert_responses_table",
        return_value=fake_table,
    ) as get_table:
        queue_responses(ensemble, "iter-0", workflow_config, sumo_uploader)

    get_table.assert_called_once_with(ensemble, response_type)
    sumo_uploader.queue_table.assert_called_once()
    queued_table, metadata = sumo_uploader.queue_table.call_args.args
    assert queued_table == fake_table
    assert metadata["data"]["content"] == content
    assert metadata["data"]["is_observation"] is False
    standard_result = metadata["data"]["standard_result"]
    assert standard_result["name"] == f"responses_{response_type}"
    assert standard_result["file_schema"]["version"] == schema_version
    assert metadata["data"]["table_index"] == ["realization", "response_key"]
    assert metadata["fmu"]["ensemble"]["name"] == "iter-0"


@pytest.mark.parametrize(
    "queue_responses",
    [_queue_ert_obs_summary_responses, _queue_ert_responses_rft],
)
def test_queue_ert_responses_does_nothing_when_table_is_none(
    queue_responses: Callable[..., None],
    workflow_config: PostSimulationConfig,
) -> None:
    """When get_ert_responses_table returns None queue_table is not called."""
    sumo_uploader = MagicMock()

    with patch(
        "fmu.dataio._workflows.fmu_post_sim.main.get_ert_responses_table",
        return_value=None,
    ):
        queue_responses(MagicMock(), "iter-0", workflow_config, sumo_uploader)

    sumo_uploader.queue_table.assert_not_called()


def test_upload_ert_observations_responses_queues_all_tables_then_uploads(
    workflow_config: PostSimulationConfig,
) -> None:
    """Summary and RFT observations and responses are queued before one upload."""
    ensemble_name = "ens"
    ensemble = MagicMock()
    run_paths = MagicMock()
    sumo_uploader = MagicMock()

    with (
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main._get_ensemble_name",
            return_value=ensemble_name,
        ),
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main._queue_ert_observations"
        ) as queue_observations,
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main._queue_ert_obs_summary_responses"
        ) as queue_summary_responses,
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main._queue_ert_responses_rft"
        ) as queue_rft_responses,
    ):
        _upload_ert_observations_responses(
            ensemble, run_paths, workflow_config, sumo_uploader
        )

    assert queue_observations.call_args_list == [
        call(ensemble, ensemble_name, workflow_config, sumo_uploader, obs_type)
        for obs_type in (ObservationType.summary, ObservationType.rft)
    ]
    queue_summary_responses.assert_called_once_with(
        ensemble, ensemble_name, workflow_config, sumo_uploader
    )
    queue_rft_responses.assert_called_once_with(
        ensemble, ensemble_name, workflow_config, sumo_uploader
    )
    sumo_uploader.upload.assert_called_once_with()


def test_post_simulation_uploads_without_arguments(
    workflow_config: PostSimulationConfig,
) -> None:
    """The workflow resolves its configuration and uploader from the Ert run."""
    ensemble = MagicMock()
    run_paths = MagicMock()
    run_paths.substitutions = {
        "<SUMO_CASEPATH>": str(workflow_config.casepath),
    }
    with (
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main.SumoUploaderInterface"
        ) as uploader,
        patch.object(
            PostSimulationConfig,
            "build_postsim_config",
            return_value=workflow_config,
        ) as build_config,
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main._upload_ert_observations_responses"
        ) as upload,
    ):
        WfFmuPostSimulation().run(ensemble, run_paths)

    build_config.assert_called_once_with(run_paths, workflow_config.casepath)
    uploader.assert_called_once()
    upload.assert_called_once_with(
        ensemble=ensemble,
        run_paths=run_paths,
        workflow_config=workflow_config,
        sumo_uploader=uploader.return_value,
    )


@pytest.mark.parametrize("casepath", [None, "relative/path", "<UNDEFINED>"])
def test_post_simulation_requires_absolute_casepath(casepath: str | None) -> None:
    """The workflow fails without an absolute <SUMO_CASEPATH>."""
    run_paths = MagicMock()
    run_paths.substitutions = {"<SUMO_CASEPATH>": casepath}
    with (
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main.SumoUploaderInterface"
        ) as uploader,
        pytest.raises(ValueError),
    ):
        WfFmuPostSimulation().run(MagicMock(), run_paths)
    uploader.assert_not_called()


def test_post_simulation_requires_existing_case_metadata(tmp_path: Path) -> None:
    """The workflow fails when the case has not been registered first."""
    run_paths = MagicMock()
    run_paths.substitutions = {"<SUMO_CASEPATH>": str(tmp_path)}
    with (
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main.SumoUploaderInterface"
        ) as uploader,
        pytest.raises(ValueError, match="Run WF_CREATE_CASE_METADATA"),
    ):
        WfFmuPostSimulation().run(MagicMock(), run_paths)
    uploader.assert_not_called()
