"""Test the dataio re-export of preprocessed data through ExportDataPreprocessed."""

import base64
import hashlib
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import xtgeo
import yaml
from fmu.datamodels.fmu_results.fmu_results import FmuResultsSchema
from fmu.datamodels.fmu_results.global_configuration import GlobalConfiguration

from fmu import dataio
from fmu.dataio._export import export_metadata_file
from fmu.dataio._metadata import ERT_RELATIVE_CASE_METADATA_FILE
from fmu.dataio.exceptions import InvalidMetadataError

logger = logging.getLogger(__name__)

PREPROCESSED_SURFACEPATH = (
    "share/preprocessed/maps/mysubfolder/topvolantis--20240802_20200909.gri"
)


def read_metadata(objmetafile: str | Path) -> dict[str, Any]:
    with open(objmetafile, encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def export_preprocessed_surface(
    config: dict | GlobalConfiguration, regsurf: xtgeo.RegularSurface
) -> tuple[Path, Path]:
    edata = dataio.ExportData(
        config=config,
        preprocessed=True,
        name="TopVolantis",
        content="depth",
        timedata=[["20240802", "moni"], ["20200909", "base"]],
        subfolder="mysubfolder",
    )
    surfacepath = Path(edata.export(regsurf))
    metafile = surfacepath.parent / f".{surfacepath.name}.yml"
    return surfacepath, metafile


@pytest.mark.parametrize("checksum_encoding", ["base64", "hex"])
@pytest.mark.filterwarnings("error:The preprocessed file seems to have been modified")
def test_export_preprocessed_surfacefile(
    runpath_prehook: Path,
    rmsglobalconfig: dict[str, Any],
    regsurf: xtgeo.RegularSurface,
    remove_ert_env: Callable[[], None],
    set_ert_env_prehook: Callable[[], None],
    checksum_encoding: str,
) -> None:
    """
    Test re-exporting a preprocessed surface in a fmu run, and check that the
    existing metadata is updated with fmu/file/tracklog information and
    the _preprocessed flag is removed.
    """
    # mock being outside of FMU and export preprocessed surface
    remove_ert_env()
    surfacepath, metafile = export_preprocessed_surface(rmsglobalconfig, regsurf)

    existing_meta = read_metadata(metafile)
    digest = hashlib.md5(surfacepath.read_bytes()).digest()
    if checksum_encoding == "hex":
        existing_meta["file"]["checksum_md5"] = digest.hex().upper()
        existing_meta["version"] = "0.26.0"
        existing_meta["$schema"] = (
            "https://main-fmu-schemas-prod.radix.equinor.com/"
            "schemas/0.26.0/fmu_results.json"
        )
        export_metadata_file(file=metafile, metadata=existing_meta)
    # check that '_preprocesssed' is originally present
    assert existing_meta is not None
    assert "_preprocessed" in existing_meta

    # run the re-export of the preprocessed data inside an mocked FMU run
    set_ert_env_prehook()
    edata = dataio.ExportPreprocessedData(is_observation=True, casepath=runpath_prehook)
    # generate the updated metadata
    metadata = edata.generate_metadata(surfacepath)
    assert metadata["file"]["checksum_md5"] == base64.b64encode(digest).decode("ascii")
    assert metadata["version"] == FmuResultsSchema.VERSION
    assert metadata["$schema"] == FmuResultsSchema.url()

    # check that _preprocessed is removed
    assert "_preprocessed" not in metadata

    # check that the fmu block is added
    assert "fmu" in metadata
    assert metadata["fmu"]["context"]["stage"] == "case"
    assert "realization" not in metadata["fmu"]

    # check that the file paths are updated. The relative_path should be
    # equal to the initial export except for the share folder
    relative_path = PREPROCESSED_SURFACEPATH.replace("preprocessed", "observations")
    absolute_path = runpath_prehook / relative_path
    assert metadata["file"]["relative_path"] == relative_path
    assert metadata["file"]["relative_path_dir"] == str(Path(relative_path).parent)
    assert "runpath_relative_path_dir" not in metadata["file"]
    assert metadata["file"]["absolute_path"] == str(absolute_path)

    # check that the tracklog contains two events and the last is a "merged" event
    assert len(metadata["tracklog"]) == 2
    assert "merged" in metadata["tracklog"][-1]["event"]

    #  check that for all other keys the new metadata is equal to the existing
    for key, value in existing_meta.items():
        if key not in [
            "fmu",
            "file",
            "tracklog",
            "_preprocessed",
            "version",
            "$schema",
        ]:
            assert metadata[key] == value

    # do the actual export and check that both files exists
    edata.export(surfacepath)
    metafile = absolute_path.parent / f".{absolute_path.name}.yml"
    assert absolute_path.exists()
    assert metafile.exists()


def test_export_to_results_folder(
    runpath_prehook: Path,
    rmsglobalconfig: dict[str, Any],
    regsurf: xtgeo.RegularSurface,
    remove_ert_env: Callable[[], None],
    set_ert_env_prehook: Callable[[], None],
) -> None:
    """
    Test re-exporting a preprocessed surface in a fmu run, and see that it works
    storing to the case/share/results folder
    """
    # mock being outside of FMU and export preprocessed surface
    remove_ert_env()
    surfacepath, _ = export_preprocessed_surface(rmsglobalconfig, regsurf)

    # run the re-export of the preprocessed data inside an mocked FMU run
    set_ert_env_prehook()
    edata = dataio.ExportPreprocessedData(
        is_observation=False, casepath=runpath_prehook
    )

    # check that the export has been to the case/share/results folder
    relative_path = PREPROCESSED_SURFACEPATH.replace("preprocessed", "results")

    filepath = Path(edata.export(surfacepath))
    assert filepath == runpath_prehook / relative_path

    metafile = filepath.parent / f".{filepath.name}.yml"
    assert metafile.exists()


def test_outdated_metadata(
    runpath_prehook: Path,
    rmsglobalconfig: dict[str, Any],
    regsurf: xtgeo.RegularSurface,
    remove_ert_env: Callable[[], None],
    set_ert_env_prehook: Callable[[], None],
) -> None:
    """
    Test that a warning is given when trying to re-export preprocessed data
    and the existing metadata is not according to the latest data standard.
    Also test that if using generate_metadata directly an error is raised.
    """
    # mock being outside of FMU and export preprocessed surface
    remove_ert_env()
    surfacepath, metafile = export_preprocessed_surface(rmsglobalconfig, regsurf)

    # modify existing metadata file to make it 'outdated'
    metadata = read_metadata(metafile)
    del metadata["data"]  # pretend data was not required before
    export_metadata_file(file=metafile, metadata=metadata)

    # run the re-export of the preprocessed data inside an mocked FMU run
    set_ert_env_prehook()

    edata = dataio.ExportPreprocessedData(is_observation=True, casepath=runpath_prehook)
    # error should be raised when trying to use the generate_metadata function
    with pytest.raises(InvalidMetadataError, match="outdated"):
        edata.generate_metadata(surfacepath)

    # warning should be printed when trying to use the export function
    with pytest.warns(UserWarning, match="outdated"):
        edata.export(surfacepath)


def test_export_without_existing_meta(
    runpath_prehook: Path,
    rmsglobalconfig: dict[str, Any],
    regsurf: xtgeo.RegularSurface,
    remove_ert_env: Callable[[], None],
    set_ert_env_prehook: Callable[[], None],
) -> None:
    """
    Test that a warning is raised if metadata is not existing for a file
    and that the file is copied anyway
    """
    # mock being outside of FMU and export preprocessed surface
    remove_ert_env()
    surfacepath, metafile = export_preprocessed_surface(rmsglobalconfig, regsurf)

    # mock being inside of FMU
    set_ert_env_prehook()

    # delete the metafile
    metafile.unlink()
    edata = dataio.ExportPreprocessedData(is_observation=True, casepath=runpath_prehook)
    # test that error is raised when creating metadata
    with pytest.raises(RuntimeError, match="Could not detect existing metadata"):
        edata.generate_metadata(surfacepath)

    # test that warning is issued when doing an export
    with pytest.warns(UserWarning, match="Could not detect existing metadata"):
        filepath = edata.export(surfacepath)

    # check that the file have been copied into the fmu case path
    assert Path(filepath).exists()
    assert filepath.startswith(str(runpath_prehook))


def test_preprocessed_surface_modified_post_export(
    runpath_prehook: Path,
    rmsglobalconfig: dict[str, Any],
    regsurf: xtgeo.RegularSurface,
    remove_ert_env: Callable[[], None],
    set_ert_env_prehook: Callable[[], None],
) -> None:
    """
    Test that a warning is raised if the md5sum for the file does not match
    the 'file.checksum_md5' in the existing metadata
    """
    # mock being outside of FMU and export preprocessed surface
    remove_ert_env()
    surfacepath, metafile = export_preprocessed_surface(rmsglobalconfig, regsurf)

    # modify existing metadata file to make the md5sum inconsistent
    metadata = read_metadata(metafile)
    metadata["file"]["checksum_md5"] = "dummy_modified"
    export_metadata_file(file=metafile, metadata=metadata)

    # run the re-export of the preprocessed data inside an mocked FMU run
    set_ert_env_prehook()

    # should issue warning
    with pytest.warns(UserWarning, match="seems to have been modified"):
        dataio.ExportPreprocessedData(
            is_observation=True, casepath=runpath_prehook
        ).export(surfacepath)


def test_preprocessed_surface_size_bytes_matches_file_post_export(
    runpath_prehook: Path,
    rmsglobalconfig: dict[str, Any],
    regsurf: xtgeo.RegularSurface,
    remove_ert_env: Callable[[], None],
    set_ert_env_prehook: Callable[[], None],
) -> None:
    """
    Test that the size_bytes in the exported metadata matches the actual
    file size of the exported object file.
    """
    # mock being outside of FMU and export preprocessed surface
    remove_ert_env()
    surfacepath, _ = export_preprocessed_surface(rmsglobalconfig, regsurf)

    # run the re-export of the preprocessed data inside a mocked FMU run
    set_ert_env_prehook()
    edata = dataio.ExportPreprocessedData(is_observation=True, casepath=runpath_prehook)

    # generate the updated metadata and check size_bytes matches source file
    metadata = edata.generate_metadata(surfacepath)
    assert metadata["file"]["size_bytes"] == surfacepath.stat().st_size

    # do the actual export and verify size_bytes matches the copied file
    filepath = Path(edata.export(surfacepath))
    metafile = filepath.parent / f".{filepath.name}.yml"
    exported_meta = read_metadata(metafile)
    assert exported_meta["file"]["size_bytes"] == filepath.stat().st_size


def test_preprocessed_surface_fmucontext_not_case(
    set_ert_env_forward: Callable[[], None],
) -> None:
    """
    Test that an error is raised if ExportPreprocessedData is used
    in other fmu_context than 'case'
    """

    # error should be raised when outside of FMU
    with pytest.raises(RuntimeError, match="Only possible to run re-export"):
        dataio.ExportPreprocessedData(casepath="dummy")

    # error should be raised when running on forward_model in FMU
    set_ert_env_forward()
    with (
        pytest.warns(UserWarning, match="Could not detect the case metadata"),
        pytest.raises(RuntimeError, match="Only possible to run re-export"),
    ):
        dataio.ExportPreprocessedData(casepath="dummy")


def test_preprocessed_surface_invalid_casepath(runpath_prehook: Path) -> None:
    """Test that an error is raised if casepath is wrong or no case meta exist"""

    # error should be raised when running on a casepath without case metadata
    # note UserWarning is emitted initially by ExportData
    with (
        pytest.warns(UserWarning),
        pytest.raises(ValueError, match="Could not detect valid case metadata"),
    ):
        dataio.ExportPreprocessedData(casepath="dummy")

    # shall work when casepath that contains case matadata is provided
    dataio.ExportPreprocessedData(casepath=runpath_prehook)

    # delete the case matadata and see that it fails
    metacase_file = runpath_prehook / ERT_RELATIVE_CASE_METADATA_FILE
    metacase_file.unlink()
    with (
        pytest.warns(UserWarning),
        pytest.raises(ValueError, match="Could not detect valid case metadata"),
    ):
        dataio.ExportPreprocessedData(casepath=runpath_prehook)


def test_export_non_preprocessed_data(
    runpath_prehook: Path,
    rmsglobalconfig: dict[str, Any],
    regsurf: xtgeo.RegularSurface,
    remove_ert_env: Callable[[], None],
    set_ert_env_prehook: Callable[[], None],
) -> None:
    """Test that if not exported with fmu_context='preprocessed' error is raised"""
    # mock being outside of FMU
    remove_ert_env()
    surfacepath = dataio.ExportData(
        config=rmsglobalconfig,
        fmu_context=None,
        name="TopVolantis",
        content="depth",
    ).export(regsurf)

    assert "share/results" in surfacepath

    # mock being inside of FMU
    set_ert_env_prehook()

    # check that the error is given
    with pytest.raises(RuntimeError, match="is not supported"):
        dataio.ExportPreprocessedData(
            is_observation=True, casepath=runpath_prehook
        ).generate_metadata(surfacepath)


def test_export_preprocessed_file_exportdata_futurewarning(
    runpath_prehook: Path,
    rmsglobalconfig: dict[str, Any],
    regsurf: xtgeo.RegularSurface,
    remove_ert_env: Callable[[], None],
    set_ert_env_prehook: Callable[[], None],
) -> None:
    """
    Test that using the ExportData class to export preprocessed files
    still works (uses ExportPreprocessedData behind the scene) and
    a future warning is issued.
    """
    # mock being outside of FMU
    remove_ert_env()
    surfacepath, _ = export_preprocessed_surface(rmsglobalconfig, regsurf)

    # mock being inside of FMU
    set_ert_env_prehook()

    # Use the ExportData class instead of the ExportPreprocessedData
    edata = dataio.ExportData(
        config=rmsglobalconfig, is_observation=True, casepath=runpath_prehook
    )

    with pytest.warns(FutureWarning, match="no longer supported"):
        meta = edata.generate_metadata(surfacepath)

    assert "fmu" in meta
    assert "merged" in meta["tracklog"][-1]["event"]

    with pytest.warns(FutureWarning, match="no longer supported"):
        filepath = Path(edata.export(surfacepath))

    assert filepath.exists()
    metafile = filepath.parent / f".{filepath.name}.yml"
    assert metafile.exists()


def test_export_preprocessed_file_exportdata_casepath_on_export(
    runpath_prehook: Path,
    rmsglobalconfig: dict[str, Any],
    regsurf: xtgeo.RegularSurface,
    remove_ert_env: Callable[[], None],
    set_ert_env_prehook: Callable[[], None],
) -> None:
    """
    Test that using the ExportData class to export preprocessed files
    works also if arguments have been given on the export/generate_metadata methods
    """
    # mock being outside of FMU
    remove_ert_env()
    surfacepath, _ = export_preprocessed_surface(rmsglobalconfig, regsurf)

    # mock being inside of FMU
    set_ert_env_prehook()

    # Use the ExportData class instead of the ExportPreprocessedData
    with pytest.warns(UserWarning, match="case metadata"):
        edata = dataio.ExportData(config=rmsglobalconfig, is_observation=True)

    # test that error is thrown when missing casepath
    with pytest.raises(TypeError, match="No 'casepath' argument provided"):
        edata.export(surfacepath)

    # test that export() works if casepath is provided
    with pytest.warns(FutureWarning, match="no longer supported"):
        filepath = Path(edata.export(surfacepath, casepath=runpath_prehook))
    assert filepath.exists()
    metafile = filepath.parent / f".{filepath.name}.yml"
    assert metafile.exists()

    # Use the ExportData class instead of the ExportPreprocessedData
    with pytest.warns(UserWarning, match="case metadata"):
        edata = dataio.ExportData(config=rmsglobalconfig, is_observation=True)

    # test that error is thrown when missing casepath
    with pytest.raises(TypeError, match="No 'casepath' argument provided"):
        edata.generate_metadata(surfacepath)

    # test that generate_metadata() works if casepath is provided
    with pytest.warns(FutureWarning):
        meta = edata.generate_metadata(
            surfacepath,
            casepath=runpath_prehook,
        )

    assert "fmu" in meta
    assert "merged" in meta["tracklog"][-1]["event"]


def test_validate_object_rejects_non_path_input() -> None:
    """_validate_object rejects inputs that are neither str nor Path."""
    with pytest.raises(ValueError, match="Only file paths are supported"):
        dataio.ExportPreprocessedData._validate_object(123)  # type: ignore[arg-type]


def test_validate_object_rejects_missing_file(tmp_path: Path) -> None:
    """_validate_object rejects a path that does not exist on disk."""
    with pytest.raises(FileNotFoundError, match="does not exist"):
        dataio.ExportPreprocessedData._validate_object(tmp_path / "missing.gri")


def test_get_relative_export_path_rejects_misleading_path(
    runpath_prehook: Path,
) -> None:
    """Paths containing 'share/preprocessed' as a substring only are rejected."""
    edata = dataio.ExportPreprocessedData(casepath=runpath_prehook)
    misleading = Path("/private/eshare/preprocessed/foo.gri")  # eshare, not share
    with pytest.raises(RuntimeError, match="not inside a 'share/preprocessed/'"):
        edata._get_relative_export_path(misleading)


def test_require_preprocessed_flag_rejects_missing_key(
    runpath_prehook: Path,
) -> None:
    """Metadata without a truthy '_preprocessed' key is rejected."""
    edata = dataio.ExportPreprocessedData(casepath=runpath_prehook)
    with pytest.raises(ValueError, match="Missing entry '_preprocessed'"):
        edata._require_preprocessed_flag({})
