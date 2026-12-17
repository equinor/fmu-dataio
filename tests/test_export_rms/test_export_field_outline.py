"""Test the dataio running RMS specific utility function for field outline"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock
from unittest.mock import MagicMock

import jsonschema
import numpy as np
import pyarrow.parquet as pq
import pytest
import yaml
from fmu.datamodels.standard_results.enums import StandardResultName
from fmu.datamodels.standard_results.field_outline import (
    FieldOutlineResult,
    FieldOutlineSchema,
)
from pytest import MonkeyPatch

from fmu import dataio
from fmu.dataio._global_config import RELATIVE_GLOBAL_VARIABLES_PATH
from fmu.dataio._logging import null_logger

if TYPE_CHECKING:
    import xtgeo

    from fmu.dataio.export.rms.field_outline import _ExportFieldOutline


logger = null_logger(__name__)


@pytest.fixture
def mock_export_class(
    mock_project_variable: MagicMock,
    monkeypatch: MonkeyPatch,
    rmssetup_with_fmuconfig: Path,
    xtgeo_fault_lines: list[xtgeo.Polygons],
) -> Generator[_ExportFieldOutline]:
    # needed to find the global config at correct place
    monkeypatch.chdir(rmssetup_with_fmuconfig)

    from fmu.dataio.export.rms.field_outline import (
        _ExportFieldOutline,
    )

    with mock.patch(
        "fmu.dataio.export.rms.field_outline.xtgeo.polygons_from_rms"
    ) as mock_polygons_from_rms:
        # Mock the return value of xtgeo.polygons_from_rms
        mock_polygons_from_rms.return_value = xtgeo_fault_lines[0]

        yield _ExportFieldOutline(mock_project_variable)


@pytest.mark.usefixtures("inside_rms_interactive")
def test_files_exported_with_metadata(
    mock_export_class: _ExportFieldOutline,
    rmssetup_with_fmuconfig: Path,
) -> None:
    """Test that the standard_result is set correctly in the metadata"""

    mock_export_class.export()

    export_folder = (
        rmssetup_with_fmuconfig / "../../share/results/polygons/field_outline"
    )
    assert export_folder.exists()

    assert (export_folder / "field_outline.parquet").exists()


@pytest.mark.usefixtures("inside_rms_interactive")
def test_standard_result_in_metadata(
    mock_export_class: _ExportFieldOutline,
) -> None:
    """Test that the standard_result is set correctly in the metadata"""

    out = mock_export_class.export()
    metadata = dataio.read_metadata(out.items[0].absolute_path)

    assert "standard_result" in metadata["data"]
    assert (
        metadata["data"]["standard_result"]["name"] == StandardResultName.field_outline
    )
    assert (
        metadata["data"]["standard_result"]["file_schema"]["version"]
        == FieldOutlineSchema.VERSION
    )
    assert (
        metadata["data"]["standard_result"]["file_schema"]["url"]
        == FieldOutlineSchema.url()
    )


@pytest.mark.usefixtures("inside_rms_interactive")
def test_public_export_function(
    mock_project_variable: MagicMock,
    mock_export_class: _ExportFieldOutline,
) -> None:
    """Test that the export function works"""

    from fmu.dataio.export.rms import export_field_outline

    out = export_field_outline(mock_project_variable)

    assert len(out.items) == 1

    metadata = dataio.read_metadata(out.items[0].absolute_path)

    assert metadata["data"]["content"] == "field_outline"
    assert metadata["data"]["field_outline"]["contact"] == "fwl"
    assert metadata["access"]["classification"] == "internal"
    assert (
        metadata["data"]["standard_result"]["name"] == StandardResultName.field_outline
    )
    assert metadata["data"]["format"] == "parquet"


@pytest.mark.usefixtures("inside_rms_interactive")
def test_public_export_honors_restricted_config_classification(
    mock_project_variable: MagicMock,
    rmssetup_with_fmuconfig: Path,
    monkeypatch: MonkeyPatch,
    mock_export_class: _ExportFieldOutline,
) -> None:
    """Test that restricted classification in config is reflected in metadata."""

    from fmu.dataio.export.rms import export_field_outline

    monkeypatch.chdir(rmssetup_with_fmuconfig)
    global_config_path = rmssetup_with_fmuconfig / RELATIVE_GLOBAL_VARIABLES_PATH

    with global_config_path.open(encoding="utf-8") as stream:
        global_config = yaml.safe_load(stream)

    # set the classification to restricted
    assert global_config["access"]["classification"] == "internal"
    global_config["access"]["classification"] = "restricted"

    with global_config_path.open("w", encoding="utf-8") as stream:
        yaml.safe_dump(global_config, stream)

    out = export_field_outline(mock_project_variable)

    metadata = dataio.read_metadata(out.items[0].absolute_path)
    assert metadata["access"]["classification"] == "restricted"


@pytest.mark.usefixtures("inside_rms_interactive")
def test_config_missing(
    mock_project_variable: MagicMock,
    rmssetup_with_fmuconfig: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Test that an exception is raised if the config is missing."""

    from fmu.dataio.export.rms import export_field_outline

    # move up one directory to trigger not finding the config
    monkeypatch.chdir(rmssetup_with_fmuconfig.parent)

    with pytest.raises(FileNotFoundError, match="Could not find"):
        export_field_outline(mock_project_variable)


@pytest.mark.usefixtures("inside_rms_interactive")
def test_payload_validates_against_model(
    mock_export_class: _ExportFieldOutline,
) -> None:
    """Tests that the table exported is validated against the payload result
    model."""

    out = mock_export_class.export()
    df = (
        pq.read_table(out.items[0].absolute_path)
        .to_pandas()
        .replace(np.nan, None)
        .to_dict(orient="records")
    )
    FieldOutlineResult.model_validate(df)  # Throws if invalid


@pytest.mark.usefixtures("inside_rms_interactive")
def test_payload_validates_against_schema(
    mock_export_class: _ExportFieldOutline,
) -> None:
    """Tests that the table exported is validated against the payload result
    schema."""

    out = mock_export_class.export()
    df = (
        pq.read_table(out.items[0].absolute_path)
        .to_pandas()
        .replace(np.nan, None)
        .to_dict(orient="records")
    )
    jsonschema.validate(
        instance=df, schema=FieldOutlineSchema.dump()
    )  # Throws if invalid
