"""Check conversion of observation tables produced by ERT storage."""

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import get_args

import jsonschema
import pyarrow as pa
import pytest
from ert.config import ErtConfig, RFTConfig
from ert.config.parsing.observations_parser import ObservationType as ErtObservationType
from ert.storage import Ensemble, open_storage
from fmu.datamodels import (
    ErtObservationsBreakthroughResult,
    ErtObservationsBreakthroughSchema,
    ErtObservationsRftResult,
    ErtObservationsRftSchema,
    ErtObservationsSeismicResult,
    ErtObservationsSeismicSchema,
    ErtObservationsSummaryResult,
    ErtObservationsSummarySchema,
)
from pydantic import BaseModel

from fmu.dataio._workflows.case._observations import (
    ObservationType,
    get_ert_observations_table,
)

from .ert_config_utils import (
    add_breakthrough_observations,
    add_rft_observations,
    add_seismic_observations,
    add_summary_observations,
)

HAS_SEISMIC_OBSERVATIONS = hasattr(ErtObservationType, "SEISMIC")


def _assert_table_columns_match_row_model(
    table: pa.Table, row_model: type[BaseModel]
) -> None:
    model_fields = row_model.model_fields
    table_columns = set(table.column_names)
    required_fields = {
        name for name, field in model_fields.items() if field.is_required()
    }

    assert required_fields <= table_columns
    assert table_columns <= set(model_fields)


@pytest.fixture
def observation_ensemble(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Ensemble]:
    """Create stored observations through ERT's public APIs."""
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "observations.ert"
    config_path.write_text(
        "NUM_REALIZATIONS 1\nECLBASE ECLIPSE_%d\nOBS_CONFIG observations\n",
        encoding="utf-8",
    )
    add_summary_observations(config_path)
    add_breakthrough_observations(config_path)
    add_rft_observations(config_path)
    config = ErtConfig.from_file(str(config_path))

    with open_storage(tmp_path / "storage", "w") as storage:
        experiment = storage.create_experiment(
            experiment_config={
                "observations": [
                    observation.model_dump(mode="json")
                    for observation in config.observation_declarations
                ],
                "shape_registry": config.shape_registry.model_dump(mode="json"),
                # ERT 23 needs a response configuration to store RFT observations.
                "response_configuration": [
                    RFTConfig(input_files=["ECLIPSE_%d"]).model_dump(mode="json")
                ],
            },
        )
        assert set(experiment.observations) == {"summary", "breakthrough", "rft"}
        yield experiment.create_ensemble(ensemble_size=1, name="observations")


@pytest.fixture
def seismic_observation_ensemble(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Ensemble]:
    """Create stored seismic observations through ERT's public APIs."""
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "observations.ert"
    config_path.write_text(
        "NUM_REALIZATIONS 1\nECLBASE ECLIPSE_%d\nOBS_CONFIG observations\n",
        encoding="utf-8",
    )
    add_seismic_observations(config_path)
    config = ErtConfig.from_file(str(config_path))

    with open_storage(tmp_path / "storage", "w") as storage:
        experiment = storage.create_experiment(
            experiment_config={
                "observations": [
                    observation.model_dump(mode="json")
                    for observation in config.observation_declarations
                ],
                "shape_registry": config.shape_registry.model_dump(mode="json"),
            },
        )
        assert set(experiment.observations) == {"seismic"}
        yield experiment.create_ensemble(ensemble_size=1, name="observations")


def test_stored_rft_observations(observation_ensemble: Ensemble) -> None:
    """Stored RFT observations retain their values and satisfy the RFT schema."""
    table = get_ert_observations_table(observation_ensemble, ObservationType.rft)
    assert table is not None
    row_model = get_args(ErtObservationsRftResult.model_fields["root"].annotation)[0]
    _assert_table_columns_match_row_model(table, row_model)
    rows = table.to_pylist()

    assert rows == [
        {
            "response_key": "R_A6:2018-01-01:PRESSURE",
            "well": "R_A6",
            "date": "2018-01-01",
            "tvd": 8400.0,
            "md": None,
            "zone": "ZONE1",
            "observation_value": 3800.0,
            "observation_error": 30.5,
            "east": 9500.0,
            "north": 10500.5,
            "property": "PRESSURE",
        }
    ]
    jsonschema.validate(instance=rows, schema=ErtObservationsRftSchema.dump())


def test_stored_summary_observations(observation_ensemble: Ensemble) -> None:
    """Stored summary observations retain their values and satisfy the schema."""
    table = get_ert_observations_table(observation_ensemble, ObservationType.summary)
    assert table is not None
    root_field = ErtObservationsSummaryResult.model_fields["root"]
    row_model = get_args(root_field.annotation)[0]
    _assert_table_columns_match_row_model(table, row_model)
    rows = table.to_pylist()

    assert len(rows) == 2
    assert [row["response_key"] for row in rows] == ["FOPR", "FGPT"]
    assert [row["time"] for row in rows] == [
        datetime(2020, 1, 1),
        datetime(2025, 1, 1),
    ]
    assert [row["observation_value"] for row in rows] == pytest.approx([0.9, 100.5])
    assert [row["observation_error"] for row in rows] == pytest.approx([0.05, 10.0])
    for row in rows:
        assert row["east"] is None
        assert row["north"] is None
        row["time"] = row["time"].isoformat()

    jsonschema.validate(instance=rows, schema=ErtObservationsSummarySchema.dump())


def test_stored_breakthrough_observations(observation_ensemble: Ensemble) -> None:
    """Stored breakthrough observations retain their values and satisfy the schema."""
    table = get_ert_observations_table(
        observation_ensemble, ObservationType.breakthrough
    )
    assert table is not None
    root_field = ErtObservationsBreakthroughResult.model_fields["root"]
    row_model = get_args(root_field.annotation)[0]
    _assert_table_columns_match_row_model(table, row_model)
    rows = table.to_pylist()

    assert len(rows) == 2
    assert [row["response_key"] for row in rows] == [
        "BREAKTHROUGH:FOPR",
        "BREAKTHROUGH:FGPT",
    ]
    assert [row["time"] for row in rows] == [
        datetime(2020, 1, 1),
        datetime(2025, 1, 1),
    ]
    assert [row["observation_value"] for row in rows] == [0.0, 0.0]
    assert [row["observation_error"] for row in rows] == pytest.approx([0.05, 10.0])
    assert [row["threshold"] for row in rows] == [0.5, 50.0]
    for row in rows:
        assert row["east"] is None
        assert row["north"] is None
        row["time"] = row["time"].isoformat()

    jsonschema.validate(instance=rows, schema=ErtObservationsBreakthroughSchema.dump())


@pytest.mark.skipif(
    not HAS_SEISMIC_OBSERVATIONS,
    reason="Installed ERT does not support SEISMIC_OBSERVATION",
)
def test_stored_seismic_observations(
    seismic_observation_ensemble: Ensemble,
) -> None:
    """Stored seismic observations exclude boundary IDs and satisfy the schema."""
    table = get_ert_observations_table(
        seismic_observation_ensemble, ObservationType.seismic
    )
    assert table is not None
    root_field = ErtObservationsSeismicResult.model_fields["root"]
    row_model = get_args(root_field.annotation)[0]
    _assert_table_columns_match_row_model(table, row_model)
    assert "boundary_id" not in table.column_names
    rows = table.to_pylist()

    assert rows == [
        {
            "response_key": "seismic_observations",
            "observation_value": pytest.approx(0.42),
            "observation_error": pytest.approx(0.05),
            "east": 456000.0,
            "north": 6789000.0,
        },
        {
            "response_key": "seismic_observations",
            "observation_value": pytest.approx(0.84),
            "observation_error": pytest.approx(0.10),
            "east": 456100.0,
            "north": 6789100.0,
        },
    ]
    jsonschema.validate(instance=rows, schema=ErtObservationsSeismicSchema.dump())
