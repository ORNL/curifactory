import pytest

from curifactory.experimental.artifact import Artifact
from curifactory.experimental.pipeline import pipeline
from curifactory.experimental.staging import stage


def test_import_module_w_error(test_manager):
    """Importing a broken module should fail"""
    with pytest.raises(ModuleNotFoundError):
        test_manager.quietly_import_module(
            "test.experimental.pipelines.broken.something"
        )


def test_bad_import_gets_added_to_failed_imports(test_manager):
    """When an import from import_pipelines_from_module fails,
    it should be added to the dictionary"""
    test_manager.import_pipelines_from_module(
        "test.experimental.pipelines.broken.something"
    )
    print(test_manager.failed_imports)
    assert "test.experimental.pipelines.broken.something" in test_manager.failed_imports


def test_record_pipeline_run_with_complex_param_type(test_manager):
    """Running a pipeline where a pipeline parameter is some weird dictionary with non-standard key type,
    it shouldn't break when recording in the db."""

    class WeirdType:
        def __init__(self, thing):
            self.thing = thing

    @stage(Artifact("output"))
    def do_thing(some_input):
        return some_input

    @pipeline
    def pipethings(some_input: dict):
        out = do_thing(some_input)
        return out

    p = pipethings("test", {WeirdType("what"): "yes"})
    p.run()
