import os
from test.experimental.pipelines.example import add_thingsc

import pytest

from curifactory.experimental.artifact import Artifact
from curifactory.experimental.pipeline import PipelineFromRef, pipeline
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


def test_export_run(clear_filesystem, test_manager):
    """Exporting a run and then re-importing it should correctly re-populate all of the things."""

    p1 = add_thingsc("test")
    p1.run()

    test_manager.export_run(p1.reference, "data/full", use_zip=False)

    # clear everything about that run
    with test_manager.db_connection() as db:
        db.sql(
            """
            delete from cf_run;
            delete from cf_artifact;
            delete from cf_stage;
        """
        )
        # intentionally not deleting from the rest to make sure importing
        # partially existing data doesn't break
    os.remove(p1.artifacts.thing2[0].cacher.get_path())

    with pytest.raises(KeyError):
        p2 = PipelineFromRef(p1.reference)

    test_manager.import_run(f"data/full/{p1.reference}")

    p2 = PipelineFromRef(p1.reference)
    assert p2.artifacts.thing2.get() == 9


def test_export_run_zip(clear_filesystem, test_manager):
    """Exporting a run to a zipfile and then re-importing it should correctly re-populate all of the things."""

    p1 = add_thingsc("test")
    p1.run()

    test_manager.export_run(p1.reference, "data/full", use_zip=True)

    # clear everything about that run
    with test_manager.db_connection() as db:
        db.sql(
            """
            delete from cf_run;
            delete from cf_artifact;
            delete from cf_stage;
        """
        )
        # intentionally not deleting from the rest to make sure importing
        # partially existing data doesn't break
    os.remove(p1.artifacts.thing2[0].cacher.get_path())

    with pytest.raises(KeyError):
        p2 = PipelineFromRef(p1.reference)

    test_manager.import_run(f"data/full/{p1.reference}.zip")

    p2 = PipelineFromRef(p1.reference)
    assert p2.artifacts.thing2.get() == 9
