"""Verify post-simulation exports with real Ert storage and hook execution."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, PropertyMock, patch

import ert.__main__
import jsonschema
import polars as pl
import pytest
import yaml
from ert.config import ErtConfig, RFTConfig, SummaryConfig
from ert.config.parsing.observations_parser import ObservationType as ErtObservationType
from ert.storage import Ensemble, Experiment, open_storage
from fmu.datamodels import (
    ErtObservationsBreakthroughSchema,
    ErtObservationsRftSchema,
    ErtObservationsSeismicSchema,
    ErtObservationsSummarySchema,
)
from fmu.datamodels.standard_results.ert_responses_rft import ErtResponsesRftSchema
from fmu.datamodels.standard_results.ert_responses_summary import (
    ErtResponsesSummarySchema,
)

if sys.version_info[:2] == (3, 11):
    pytest.skip("Post-simulation requires newer ERT", allow_module_level=True)

from fmu.dataio._workflows.fmu_post_sim import (  # noqa: E402
    fetch_simulation_results,
    main,
)
from fmu.dataio._workflows.fmu_post_sim._config import PostSimulationConfig  # noqa: E402
from fmu.dataio._workflows.fmu_post_sim._observation import (  # noqa: E402
    ObservationType,
    get_ert_observations_table,
)
from fmu.dataio._workflows.fmu_post_sim._responses import (  # noqa: E402
    get_ert_responses_table,
)
from fmu.dataio._workflows.fmu_post_sim.fetch_simulation_results import (  # noqa: E402
    _get_matched_observations_and_responses,
)

from .ert_config_utils import (  # noqa: E402
    add_breakthrough_observations,
    add_create_case_workflow,
    add_seismic_observations,
    add_summary_observations,
)

if TYPE_CHECKING:
    import pyarrow as pa
    from fmu.datamodels.fmu_results.global_configuration import GlobalConfiguration

RFT_RESPONSE_KEY = "R_A6:2018-01-01:PRESSURE"
# The east coordinate identifies each RFT observation and the response status
# the simulated realizations give it.
RFT_EAST_ACTIVE = 9500.0
RFT_EAST_INVALID_ZONE = 9600.0
RFT_EAST_NOT_IN_GRID = 9700.0
RFT_EAST_NO_RESPONSE = 9800.0
RFT_EASTS = [
    RFT_EAST_ACTIVE,
    RFT_EAST_INVALID_ZONE,
    RFT_EAST_NOT_IN_GRID,
    RFT_EAST_NO_RESPONSE,
]


def add_rft_observations(ert_config_path: Path) -> None:
    """Add one RFT observation for each east coordinate in RFT_EASTS."""
    obs_config = "".join(
        dedent(
            f"""
            RFT_OBSERVATION rft_obs_{index}
            {{
                WELL=R_A6;
                DATE=2018-01-01;
                PROPERTY=PRESSURE;
                VALUE={3800 + index};
                ERROR=30.5;
                TVD=8400;
                EAST={east};
                NORTH=10500.5;
                ZONE=ZONE1;
            }};
            """
        )
        for index, east in enumerate(RFT_EASTS)
    )
    with open(ert_config_path.parent / "observations", "a", encoding="utf-8") as f:
        f.write(obs_config)


@contextmanager
def open_experiment(
    tmp_path: Path,
    with_rft: bool = True,
    without_response_type: ObservationType | None = None,
    additional_observation_type: ObservationType | None = None,
) -> Iterator[Experiment]:
    """Create stored observations through ERT's public APIs."""
    config_path = tmp_path / "observations.ert"
    config_path.write_text(
        "NUM_REALIZATIONS 3\nECLBASE ECLIPSE_%d\nOBS_CONFIG observations\n",
        encoding="utf-8",
    )
    add_summary_observations(config_path)
    if additional_observation_type == ObservationType.breakthrough:
        add_breakthrough_observations(config_path)
    elif additional_observation_type == ObservationType.seismic:
        add_seismic_observations(config_path)
    response_configs: list[SummaryConfig | RFTConfig] = [
        SummaryConfig(keys=["FOPR", "FGPT"], has_finalized_keys=True)
    ]
    if with_rft:
        add_rft_observations(config_path)
        response_configs.append(RFTConfig(input_files=["ECLIPSE_%d"]))
    response_configs = [
        response
        for response in response_configs
        if response.type != without_response_type
    ]
    config = ErtConfig.from_file(str(config_path))

    with open_storage(tmp_path / "storage", "w") as storage:
        yield storage.create_experiment(
            experiment_config={
                "observations": [
                    observation.model_dump(mode="json")
                    for observation in config.observation_declarations
                ],
                "shape_registry": config.shape_registry.model_dump(mode="json"),
                "response_configuration": [
                    response_config.model_dump(mode="json")
                    for response_config in response_configs
                ],
            },
        )


def save_summary_responses(ensemble: Ensemble, realization: int) -> None:
    """Simulate FOPR at the observed time and at an unobserved time."""
    ensemble.save_response(
        "summary",
        pl.DataFrame(
            {
                "response_key": ["FOPR", "FOPR"],
                "time": [datetime(2020, 1, 1), datetime(2019, 1, 1)],
                "values": [10.0 + realization, 99.0],
            },
            schema_overrides={"time": pl.Datetime("ms"), "values": pl.Float32},
        ),
        realization,
    )


def save_rft_responses(ensemble: Ensemble, realization: int) -> None:
    """Simulate RFT responses in the grid cells of two of the observations."""
    ensemble.save_response(
        "rft",
        pl.DataFrame(
            {
                "response_key": [RFT_RESPONSE_KEY] * 2,
                "well": ["R_A6"] * 2,
                "date": ["2018-01-01"] * 2,
                "property": ["PRESSURE"] * 2,
                "time": [datetime(2018, 1, 1)] * 2,
                "depth": [8400.0] * 2,
                "values": [100.0 + realization, 200.0 + realization],
                "well_connection_cell": [[1, 1, 1], [1, 2, 1]],
                "cell_center": [
                    [RFT_EAST_ACTIVE, 10500.5, 8400.0],
                    [RFT_EAST_INVALID_ZONE, 10500.5, 8400.0],
                ],
                "cell_zones": [["ZONE1"], ["ZONE2"]],
            },
            schema_overrides={
                "time": pl.Date,
                "depth": pl.Float32,
                "values": pl.Float32,
                "well_connection_cell": pl.Array(pl.Int64, 3),
                "cell_center": pl.Array(pl.Float32, 3),
            },
        ),
        realization,
    )
    # Where each observation is located in the grid of this realization.
    ensemble.save_observation_location_metadata(
        pl.DataFrame(
            {
                "east": RFT_EASTS,
                "north": [10500.5] * 4,
                "tvd": [8400.0] * 4,
                "well_connection_cell": [[1, 1, 1], [1, 2, 1], None, [1, 4, 1]],
                "well_connection_cell_center": [
                    [RFT_EAST_ACTIVE, 10500.5, 8400.0],
                    [RFT_EAST_INVALID_ZONE, 10500.5, 8400.0],
                    None,
                    [RFT_EAST_NO_RESPONSE, 10500.5, 8400.0],
                ],
                "actual_zones": [["ZONE1"], ["ZONE2"], None, ["ZONE1"]],
            },
            schema_overrides={
                "east": pl.Float32,
                "north": pl.Float32,
                "tvd": pl.Float32,
                "well_connection_cell": pl.Array(pl.Int64, 3),
                "well_connection_cell_center": pl.Array(pl.Float32, 3),
            },
        ),
        realization,
    )


@pytest.fixture
def experiment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Experiment]:
    """An experiment with stored summary and RFT observations."""
    monkeypatch.chdir(tmp_path)
    with open_experiment(tmp_path) as experiment:
        yield experiment


@pytest.fixture
def simulated_ensemble(experiment: Experiment) -> Ensemble:
    """An ensemble where realizations 0 and 2 have summary and RFT responses."""
    ensemble = experiment.create_ensemble(ensemble_size=3, name="iter-0")
    for realization in (0, 2):
        save_summary_responses(ensemble, realization)
        save_rft_responses(ensemble, realization)
    return ensemble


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


@pytest.fixture
def mock_ert_runpaths(runpath_prehook: Path) -> MagicMock:
    """Create a mock Ert Runpaths object."""
    runpaths = MagicMock()
    runpaths.get_paths.return_value = [str(runpath_prehook / "realization-0/iter-0")]
    return runpaths


def _get_tables(
    ensemble: Ensemble, obs_type: ObservationType
) -> tuple[pa.Table | None, pa.Table | None]:
    observations, responses = _get_matched_observations_and_responses(
        ensemble, obs_type
    )
    return (
        get_ert_observations_table(observations, obs_type, ensemble.name),
        get_ert_responses_table(responses, obs_type),
    )


def test_summary_observations_table(simulated_ensemble: Ensemble) -> None:
    """Stored summary observations get IDs and satisfy the summary schema."""
    table, _ = _get_tables(simulated_ensemble, ObservationType.summary)
    assert table is not None
    rows = table.to_pylist()

    assert [row["response_key"] for row in rows] == ["FOPR", "FGPT"]
    assert [row["time"] for row in rows] == [
        datetime(2020, 1, 1),
        datetime(2025, 1, 1),
    ]
    assert [row["observation_value"] for row in rows] == pytest.approx([0.9, 100.5])
    assert [row["observation_error"] for row in rows] == pytest.approx([0.05, 10.0])
    assert len({row["observation_id"] for row in rows}) == 2
    for row in rows:
        row["time"] = row["time"].isoformat()

    jsonschema.validate(instance=rows, schema=ErtObservationsSummarySchema.dump())


def test_rft_observations_table(simulated_ensemble: Ensemble) -> None:
    """Stored RFT observations get IDs and satisfy the RFT schema."""
    table, _ = _get_tables(simulated_ensemble, ObservationType.rft)
    assert table is not None
    rows = table.to_pylist()

    assert [row["east"] for row in rows] == RFT_EASTS
    assert [row["observation_value"] for row in rows] == [3800, 3801, 3802, 3803]
    assert {row["response_key"] for row in rows} == {RFT_RESPONSE_KEY}
    assert {row["property"] for row in rows} == {"PRESSURE"}
    assert len({row["observation_id"] for row in rows}) == 4

    jsonschema.validate(instance=rows, schema=ErtObservationsRftSchema.dump())


@pytest.mark.parametrize("obs_type", [ObservationType.summary, ObservationType.rft])
def test_observation_ids_are_the_same_for_every_ensemble(
    obs_type: ObservationType, experiment: Experiment, simulated_ensemble: Ensemble
) -> None:
    """Observation IDs only depend on the observations of the experiment."""
    other_ensemble = experiment.create_ensemble(ensemble_size=3, name="iter-1")

    table, _ = _get_tables(simulated_ensemble, obs_type)
    other_table, _ = _get_tables(other_ensemble, obs_type)

    assert table is not None
    assert table.equals(other_table)


@pytest.mark.parametrize("obs_type", [ObservationType.summary, ObservationType.rft])
def test_matched_responses_have_error_without_status_columns(
    simulated_ensemble: Ensemble, obs_type: ObservationType
) -> None:
    _, matched = _get_matched_observations_and_responses(simulated_ensemble, obs_type)

    assert "error" in matched.columns
    assert "status" not in matched.columns
    assert "is_active" not in matched.columns


def test_summary_responses_table(simulated_ensemble: Ensemble) -> None:
    """Summary responses are matched to the observations of every realization."""
    observations, table = _get_tables(simulated_ensemble, ObservationType.summary)
    assert observations is not None
    observations_by_key = {row["response_key"]: row for row in observations.to_pylist()}

    assert table is not None
    rows = table.to_pylist()

    assert sorted(rows, key=lambda row: (row["realization"], row["response_key"])) == [
        {
            "observation_id": observations_by_key[response_key]["observation_id"],
            "realization": realization,
            "response_key": response_key,
            "response_value": response_value,
            "error": error,
            "time": observations_by_key[response_key]["time"],
        }
        for realization in (0, 2)
        for response_key, response_value, error in (
            ("FGPT", None, "no_response"),
            ("FOPR", 10.0 + realization, None),
        )
    ]
    for row in rows:
        row["time"] = row["time"].isoformat()
    jsonschema.validate(instance=rows, schema=ErtResponsesSummarySchema.dump())


def test_rft_responses_table(simulated_ensemble: Ensemble) -> None:
    """RFT responses report why an observation has no usable response."""
    observations, table = _get_tables(simulated_ensemble, ObservationType.rft)
    assert observations is not None
    east_of_observation = dict(
        zip(
            observations["observation_id"].to_pylist(),
            observations["east"].to_pylist(),
            strict=True,
        )
    )

    assert table is not None
    rows = table.to_pylist()

    assert {row["response_key"] for row in rows} == {RFT_RESPONSE_KEY}
    assert sorted(
        (
            row["realization"],
            east_of_observation[row["observation_id"]],
            row["error"],
            row["response_value"],
            row["well_connection_cell"],
        )
        for row in rows
    ) == [
        (realization, east, status, response_value, well_connection_cell)
        for realization in (0, 2)
        for east, status, response_value, well_connection_cell in (
            (RFT_EAST_ACTIVE, None, 100.0 + realization, [1, 1, 1]),
            (RFT_EAST_INVALID_ZONE, "invalid_zone", 200.0 + realization, [1, 2, 1]),
            (RFT_EAST_NOT_IN_GRID, "not_in_grid", None, None),
            (RFT_EAST_NO_RESPONSE, "no_response", None, [1, 4, 1]),
        )
    ]
    jsonschema.validate(instance=rows, schema=ErtResponsesRftSchema.dump())


@pytest.mark.parametrize(
    "response_type", [ObservationType.summary, ObservationType.rft]
)
def test_responses_table_is_none_without_simulated_realizations(
    response_type: ObservationType, experiment: Experiment
) -> None:
    """An ensemble where no realization has responses gives no response table."""
    ensemble = experiment.create_ensemble(ensemble_size=3, name="iter-0")

    observations, responses = _get_tables(ensemble, response_type)
    assert observations is not None
    assert responses is None


@pytest.mark.parametrize("obs_type", [ObservationType.summary, ObservationType.rft])
def test_stored_observations_without_response_configuration(
    obs_type: ObservationType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Observations in ERT storage do not require a matching response config."""
    monkeypatch.chdir(tmp_path)
    with open_experiment(tmp_path, without_response_type=obs_type) as experiment:
        ensemble = experiment.create_ensemble(ensemble_size=3, name="iter-0")

        assert obs_type.value in experiment.observations
        assert obs_type.value not in experiment.response_configuration
        observations, responses = _get_tables(ensemble, obs_type)
        assert observations is not None
        assert observations.num_rows == (
            2 if obs_type == ObservationType.summary else 4
        )
        assert responses is None


@pytest.mark.parametrize("obs_type", [ObservationType.summary, ObservationType.rft])
def test_upload_observations_without_response_configuration(
    obs_type: ObservationType,
    simulated_ensemble: Ensemble,
    mock_ert_runpaths: MagicMock,
    workflow_config: PostSimulationConfig,
) -> None:
    """Observations remain available and keep their IDs without a response config."""
    expected, _ = _get_tables(simulated_ensemble, obs_type)
    assert expected is not None
    response_configs = simulated_ensemble.experiment.response_configuration
    response_configs.pop(obs_type.value)
    sumo_uploader = MagicMock()

    with patch.object(
        type(simulated_ensemble.experiment),
        "response_configuration",
        new_callable=PropertyMock,
        return_value=response_configs,
    ):
        _, responses = _get_tables(simulated_ensemble, obs_type)
        assert responses is None
        with patch.object(
            fetch_simulation_results,
            "add_observation_id_hash",
            wraps=fetch_simulation_results.add_observation_id_hash,
        ) as add_ids:
            main._upload_ert_observations_responses(
                replace(
                    workflow_config,
                    ensemble=simulated_ensemble,
                    run_paths=mock_ert_runpaths,
                ),
                sumo_uploader,
            )

        assert [call.args[1] for call in add_ids.call_args_list] == [
            ObservationType.summary,
            ObservationType.rft,
        ]
    queued_tables = {
        metadata["data"]["standard_result"]["name"]: table
        for table, metadata in (
            queued.args for queued in sumo_uploader.queue_table.call_args_list
        )
    }
    assert queued_tables[f"observations_{obs_type}"].equals(expected)
    assert f"responses_{obs_type}" not in queued_tables
    other_type = (
        ObservationType.rft
        if obs_type == ObservationType.summary
        else ObservationType.summary
    )
    assert f"responses_{other_type}" in queued_tables
    sumo_uploader.upload.assert_called_once_with()


def test_upload_queues_linked_observations_and_responses(
    simulated_ensemble: Ensemble,
    mock_ert_runpaths: MagicMock,
    workflow_config: PostSimulationConfig,
) -> None:
    """Every response table refers to the observations queued along with it."""
    sumo_uploader = MagicMock()

    main._upload_ert_observations_responses(
        replace(
            workflow_config,
            ensemble=simulated_ensemble,
            run_paths=mock_ert_runpaths,
        ),
        sumo_uploader,
    )

    queued_tables = {
        metadata["data"]["standard_result"]["name"]: table
        for table, metadata in (
            queued.args for queued in sumo_uploader.queue_table.call_args_list
        )
    }
    assert list(queued_tables) == [
        "observations_summary",
        "observations_rft",
        "responses_summary",
        "responses_rft",
    ]
    for obs_type in ("summary", "rft"):
        observations = queued_tables[f"observations_{obs_type}"]
        responses = queued_tables[f"responses_{obs_type}"]
        assert set(responses["realization"].to_pylist()) == {0, 2}
        assert set(responses["observation_id"].to_pylist()) == set(
            observations["observation_id"].to_pylist()
        )
    sumo_uploader.upload.assert_called_once_with()


@pytest.mark.parametrize(
    ("obs_type", "schema", "table_index"),
    [
        (
            ObservationType.breakthrough,
            ErtObservationsBreakthroughSchema,
            ["response_key", "time"],
        ),
        pytest.param(
            ObservationType.seismic,
            ErtObservationsSeismicSchema,
            ["response_key"],
            marks=pytest.mark.skipif(
                not hasattr(ErtObservationType, "SEISMIC"),
                reason="Installed ERT does not support seismic observations",
            ),
        ),
    ],
)
def test_upload_observation_only_types(
    obs_type: ObservationType,
    schema: type[ErtObservationsBreakthroughSchema]
    | type[ErtObservationsSeismicSchema],
    table_index: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_ert_runpaths: MagicMock,
    workflow_config: PostSimulationConfig,
) -> None:
    """Stored observations are uploaded even though their responses are unsupported."""
    monkeypatch.chdir(tmp_path)
    sumo_uploader = MagicMock()
    with open_experiment(
        tmp_path, with_rft=False, additional_observation_type=obs_type
    ) as experiment:
        ensemble = experiment.create_ensemble(ensemble_size=3, name="iter-0")
        save_summary_responses(ensemble, realization=0)

        main._upload_ert_observations_responses(
            replace(workflow_config, ensemble=ensemble, run_paths=mock_ert_runpaths),
            sumo_uploader,
        )

    queued = {
        metadata["data"]["standard_result"]["name"]: (table, metadata)
        for table, metadata in (
            queued_call.args for queued_call in sumo_uploader.queue_table.call_args_list
        )
    }
    table, metadata = queued[f"observations_{obs_type}"]
    assert metadata["data"]["table_index"] == table_index
    assert table.num_rows == 2
    assert len(set(table["observation_id"].to_pylist())) == 2
    rows = table.to_pylist()
    for row in rows:
        if "time" in row:
            row["time"] = row["time"].isoformat()
    jsonschema.validate(instance=rows, schema=schema.dump())
    assert f"responses_{obs_type}" not in queued
    assert "responses_summary" in queued
    sumo_uploader.upload.assert_called_once_with()


def test_upload_skips_types_missing_from_the_experiment(
    tmp_path: Path,
    mock_ert_runpaths: MagicMock,
    workflow_config: PostSimulationConfig,
) -> None:
    """Without RFT in the experiment, the summary tables are still uploaded."""
    sumo_uploader = MagicMock()

    with open_experiment(tmp_path, with_rft=False) as experiment:
        ensemble = experiment.create_ensemble(ensemble_size=3, name="iter-0")
        save_summary_responses(ensemble, realization=0)

        main._upload_ert_observations_responses(
            replace(workflow_config, ensemble=ensemble, run_paths=mock_ert_runpaths),
            sumo_uploader,
        )

    assert [
        queued.args[1]["data"]["standard_result"]["name"]
        for queued in sumo_uploader.queue_table.call_args_list
    ] == ["observations_summary", "responses_summary"]
    sumo_uploader.upload.assert_called_once_with()


@pytest.mark.parametrize("disable_upload", [False, True])
@pytest.mark.parametrize("nested_casepath", [False, True])
def test_ert_runs_post_simulation_hook(
    fmu_snakeoil_project: Path,
    monkeypatch: pytest.MonkeyPatch,
    disable_upload: bool,
    nested_casepath: bool,
) -> None:
    """Ert runs the hook, uploading only when Sumo uploads are enabled."""
    ert_model_path = fmu_snakeoil_project / "ert/model"
    monkeypatch.chdir(ert_model_path)
    monkeypatch.setenv("SUMO_ENV", "dev")
    if disable_upload:
        monkeypatch.setenv("FMU_SUMO_NO_UPLOAD", "1")
    else:
        monkeypatch.delenv("FMU_SUMO_NO_UPLOAD", raising=False)
    ert_config_path = ert_model_path / "snakeoil.ert"

    if nested_casepath:
        config = ert_config_path.read_text(encoding="utf-8")
        user_define = "DEFINE <USER>  user\n"
        sumo_define = "DEFINE <SUMO_CASEPATH>  <SCRATCH>/<USER>/<CASE_DIR>\n"
        assert user_define in config and sumo_define in config
        config = config.replace(user_define, "")
        config = config.replace(sumo_define, sumo_define + user_define)
        ert_config_path.write_text(config, encoding="utf-8")

    add_create_case_workflow(ert_config_path)
    with open(ert_config_path, "a", encoding="utf-8") as f:
        f.write(
            "HOOK_WORKFLOW_JOB post_simulation WF_FMU_POST_SIMULATION POST_SIMULATION\n"
        )

    with (
        patch("sys.argv", ["ert", "test_run", "snakeoil.ert", "--disable-monitoring"]),
        patch(
            "fmu.dataio._workflows.fmu_post_sim.main.SumoUploaderInterface"
        ) as mock_uploader_interface,
    ):
        ert.__main__.main()

    casepath = fmu_snakeoil_project / "scratch/user/snakeoil"
    assert not (fmu_snakeoil_project / "scratch/<USER>").exists()
    with open(casepath / "share/metadata/fmu_case.yml", encoding="utf-8") as f:
        fmu_case = yaml.safe_load(f)

    if disable_upload:
        mock_uploader_interface.assert_not_called()
    else:
        mock_uploader_interface.assert_called_once_with(
            env="dev", case_uuid=fmu_case["fmu"]["case"]["uuid"]
        )
        # Snakeoil has no observations to queue, but the uploader is still called.
        mock_uploader_interface.return_value.queue_table.assert_not_called()
        mock_uploader_interface.return_value.upload.assert_called_once_with()
