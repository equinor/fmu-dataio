"""Test the post-simulation workflow that uploads observations and responses."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import polars as pl
import pyarrow as pa
import pytest
from ert.substitutions import Substitutions
from fmu.datamodels.standard_results.ert_responses_rft import ErtResponsesRftSchema
from fmu.datamodels.standard_results.ert_responses_summary import (
    ErtResponsesSummarySchema,
)

if sys.version_info[:2] == (3, 11):
    pytest.skip("Post-simulation requires newer ERT", allow_module_level=True)

from fmu.dataio._workflows.fmu_post_sim._config import PostSimulationConfig  # noqa: E402
from fmu.dataio._workflows.fmu_post_sim._observation import ObservationType  # noqa: E402
from fmu.dataio._workflows.fmu_post_sim.main import (  # noqa: E402
    WfFmuPostSimulation,
    _get_ensemble_name,
    _queue_ert_obs_summary_responses,
    _queue_ert_observations,
    _queue_ert_responses_rft,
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
        run_paths=MagicMock(),
        ensemble=MagicMock(),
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
    if obs_type == ObservationType.breakthrough:
        return pa.table(
            {
                "observation_id": ["0123456789abcdef"],
                "response_key": ["BREAKTHROUGH:FOPR"],
                "time": [datetime(2020, 1, 1)],
                "threshold": [0.5],
                "observation_value": [0.0],
                "observation_error": [0.05],
            }
        )
    if obs_type == ObservationType.seismic:
        return pa.table(
            {
                "observation_id": ["0123456789abcdef"],
                "response_key": ["seismic_observations"],
                "east": [456000.0],
                "north": [6789000.0],
                "observation_value": [0.42],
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
        "error": [None, None],
    }
    if response_type == ObservationType.rft:
        responses["response_key"] = ["R_A6:2018-01-01:PRESSURE"] * 2
        responses["well_connection_cell"] = [[1, 2, 3], [1, 2, 3]]
    else:
        responses["time"] = [datetime(2020, 1, 1), datetime(2020, 1, 1)]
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
        (ObservationType.breakthrough, ["response_key", "time"]),
        (ObservationType.seismic, ["response_key"]),
    ],
)
def test_queue_ert_observations_queues_standard_result(
    obs_type: ObservationType,
    expected_index: list[str],
    workflow_config: PostSimulationConfig,
) -> None:
    """Observations are queued with observation standard-result metadata."""
    ensemble = MagicMock()
    ensemble.name = "ert-ensemble"
    sumo_uploader = MagicMock()
    fake_table = _observations_table(obs_type)
    observations = pl.from_arrow(fake_table)
    _queue_ert_observations(
        ensemble, "iter-0", workflow_config, sumo_uploader, obs_type, observations
    )
    queued_table, metadata = sumo_uploader.queue_table.call_args.args
    assert queued_table.to_pylist() == fake_table.to_pylist()
    assert metadata["data"]["content"] == "observations"
    assert metadata["data"]["is_observation"] is True
    assert metadata["data"]["standard_result"]["name"] == f"observations_{obs_type}"
    assert metadata["data"]["table_index"] == expected_index
    assert metadata["fmu"]["ensemble"]["name"] == "iter-0"


def test_queue_ert_observations_does_nothing_when_table_is_empty(
    workflow_config: PostSimulationConfig,
) -> None:
    """Empty observation tables are not queued."""
    sumo_uploader = MagicMock()

    _queue_ert_observations(
        MagicMock(),
        "iter-0",
        workflow_config,
        sumo_uploader,
        ObservationType.rft,
        pl.DataFrame(),
    )

    sumo_uploader.queue_table.assert_not_called()


@pytest.mark.parametrize(
    "queue_responses, response_type, content, schema_version, table_index",
    [
        (
            _queue_ert_obs_summary_responses,
            ObservationType.summary,
            "simulationtimeseries",
            ErtResponsesSummarySchema.VERSION,
            ["realization", "response_key", "time"],
        ),
        (
            _queue_ert_responses_rft,
            ObservationType.rft,
            "rft",
            ErtResponsesRftSchema.VERSION,
            ["realization", "observation_id"],
        ),
    ],
)
def test_queue_ert_responses_queues_all_realizations_as_standard_result(
    queue_responses: Callable[..., None],
    response_type: ObservationType,
    content: str,
    schema_version: str,
    table_index: list[str],
    workflow_config: PostSimulationConfig,
) -> None:
    """Responses are queued as one table of all realizations with metadata."""
    sumo_uploader = MagicMock()
    fake_table = _responses_table(response_type)
    responses = pl.from_arrow(fake_table)
    queue_responses(responses, "iter-0", workflow_config, sumo_uploader)
    sumo_uploader.queue_table.assert_called_once()
    queued_table, metadata = sumo_uploader.queue_table.call_args.args
    assert queued_table.to_pylist() == fake_table.to_pylist()
    assert metadata["data"]["content"] == content
    assert metadata["data"]["is_observation"] is False
    standard_result = metadata["data"]["standard_result"]
    assert standard_result["name"] == f"responses_{response_type}"
    assert standard_result["file_schema"]["version"] == schema_version
    assert metadata["data"]["table_index"] == table_index
    assert metadata["fmu"]["ensemble"]["name"] == "iter-0"


@pytest.mark.parametrize(
    "queue_responses",
    [_queue_ert_obs_summary_responses, _queue_ert_responses_rft],
)
def test_queue_ert_responses_does_nothing_when_table_is_empty(
    queue_responses: Callable[..., None],
    workflow_config: PostSimulationConfig,
) -> None:
    """Empty response tables are not queued."""
    sumo_uploader = MagicMock()

    queue_responses(pl.DataFrame(), "iter-0", workflow_config, sumo_uploader)

    sumo_uploader.queue_table.assert_not_called()


@pytest.mark.parametrize(
    ("no_upload", "nested_casepath"),
    [(None, False), ("0", False), ("true", False), (None, True)],
)
def test_post_simulation_uploads_without_arguments(
    workflow_config: PostSimulationConfig,
    monkeypatch: pytest.MonkeyPatch,
    no_upload: str | None,
    nested_casepath: bool,
) -> None:
    """The workflow resolves its configuration and uploader from the Ert run."""
    if no_upload is None:
        monkeypatch.delenv("FMU_SUMO_NO_UPLOAD", raising=False)
    else:
        monkeypatch.setenv("FMU_SUMO_NO_UPLOAD", no_upload)
    ensemble = MagicMock()
    run_paths = MagicMock()
    if nested_casepath:
        substitutions = {
            "<SUMO_CASEPATH>": str(workflow_config.casepath.parent / "<CASE_DIR>"),
            "<CASE_DIR>": workflow_config.casepath.name,
        }
    else:
        substitutions = {"<SUMO_CASEPATH>": str(workflow_config.casepath)}
    run_paths.substitutions = Substitutions(substitutions)
    fmu_dir = MagicMock()
    with (
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main.get_fmu_directory",
            return_value=fmu_dir,
        ),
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

    build_config.assert_called_once_with(
        run_paths, ensemble, workflow_config.casepath, fmu_dir
    )
    uploader.assert_called_once()
    upload.assert_called_once_with(
        workflow_config=workflow_config,
        sumo_uploader=uploader.return_value,
    )


def test_post_simulation_skips_when_sumo_upload_is_disabled(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Skip before resolving the case, configuration, or uploader."""
    monkeypatch.setenv("FMU_SUMO_NO_UPLOAD", "1")
    run_paths = MagicMock()

    with (
        caplog.at_level(logging.INFO, logger="fmu.dataio._workflows.fmu_post_sim.main"),
        patch("fmu.dataio._workflows.fmu_post_sim.main.RunContext") as run_context,
        patch.object(PostSimulationConfig, "build_postsim_config") as build_config,
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main.SumoUploaderInterface"
        ) as uploader,
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main._upload_ert_observations_responses"
        ) as upload,
    ):
        WfFmuPostSimulation().run(MagicMock(), run_paths)

    run_paths.substitutions.substitute.assert_not_called()
    run_context.assert_not_called()
    build_config.assert_not_called()
    uploader.assert_not_called()
    upload.assert_not_called()
    assert "FMU_SUMO_NO_UPLOAD=1" in caplog.text


@pytest.mark.parametrize("casepath", [None, "", "relative/path", "<UNDEFINED>"])
def test_post_simulation_requires_absolute_casepath(casepath: str | None) -> None:
    """The workflow fails without an absolute <SUMO_CASEPATH>."""
    run_paths = MagicMock()
    run_paths.substitutions = Substitutions(
        {"<SUMO_CASEPATH>": casepath} if casepath is not None else {}
    )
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
    run_paths.substitutions = Substitutions({"<SUMO_CASEPATH>": str(tmp_path)})
    with (
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main.SumoUploaderInterface"
        ) as uploader,
        pytest.raises(ValueError) as exc_info,
    ):
        WfFmuPostSimulation().run(MagicMock(), run_paths)
    assert str(exc_info.value) == f"Missing case metadata for the given case {tmp_path}"
    uploader.assert_not_called()
