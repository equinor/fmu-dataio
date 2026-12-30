"""Verify post-simulation plugin discovery across supported ERT versions."""

import logging
from importlib.metadata import entry_points
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from ert.plugins.plugin_manager import ErtPluginManager

from fmu.dataio._workflows.fmu_post_sim import main


def test_entry_point_loads_and_registers_only_when_matching_is_available() -> None:
    """ERT can load the entry point even when it lacks the matching API."""
    entry_point = next(
        ep for ep in entry_points(group="ert") if ep.name == "fmu_post_sim"
    )
    entry_point.load()
    workflows = ErtPluginManager().get_ertscript_workflows().get_workflows()

    assert "WF_FMU_PRE_SIMULATION" in workflows
    if find_spec("ert.storage.match") is None:
        assert "WF_FMU_POST_SIMULATION" not in workflows


def test_registration_with_matching_api() -> None:
    """A compatible ERT matching API enables the workflow."""
    matching_module = SimpleNamespace(
        MatchConfig=object,
        RFTConfig=MagicMock(),
        matching_strategy=lambda: None,
    )
    config = MagicMock()
    with patch.object(main, "import_module", return_value=matching_module):
        main.ertscript_workflow(config)

    config.add_workflow.assert_called_once_with(
        main.WfFmuPostSimulation,
        "WF_FMU_POST_SIMULATION",
        description=main.DESCRIPTION,
        category="export",
    )


@pytest.mark.parametrize(
    "matching_module",
    [
        SimpleNamespace(),
        SimpleNamespace(MatchConfig=object, RFTConfig=object, matching_strategy=object),
    ],
)
def test_registration_skips_incomplete_matching_api(
    matching_module: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    """An incomplete matching module cannot support this workflow."""
    config = MagicMock()
    with patch.object(main, "import_module", return_value=matching_module):
        main.ertscript_workflow(config)

    config.add_workflow.assert_not_called()
    assert "matching API is incomplete" in caplog.text


def test_registration_skips_missing_matching_api(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The missing ERT module does not prevent other plugins from loading."""
    config = MagicMock()
    error = ModuleNotFoundError(name="ert.storage.match")
    with (
        caplog.at_level(logging.WARNING),
        patch.object(main, "import_module", side_effect=error),
    ):
        main.ertscript_workflow(config)

    config.add_workflow.assert_not_called()
    assert "matching API is missing" in caplog.text


def test_registration_does_not_hide_unrelated_import_errors() -> None:
    """A missing dependency inside ERT's matching module remains an error."""
    error = ModuleNotFoundError("another_dependency", name="another_dependency")
    with (
        patch.object(main, "import_module", side_effect=error),
        pytest.raises(ModuleNotFoundError, match="another_dependency"),
    ):
        main.ertscript_workflow(MagicMock())
