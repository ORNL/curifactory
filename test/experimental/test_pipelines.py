from pathlib import Path
from test.experimental.pipelines.example import (
    add_things,
    add_thingsc,
    pipeline_of_arts_from_pipelines,
    run_w_stage_depends,
)

from curifactory.experimental.artifact import Artifact
from curifactory.experimental.caching import JsonCacher
from curifactory.experimental.pipeline import PipelineFromRef, pipeline
from curifactory.experimental.staging import stage


def test_basic_pipeline(test_manager):
    """A stage that takes an input from another stage should resolve correctly."""
    p1 = add_things("p1", num1=2, num2=7)
    p1.run()
    assert p1.outputs.obj == 9


def test_artifact_hashes_are_different(test_manager):
    """Hash strings of artifacts produced from different parameters (including from previous stages) should be different"""
    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=8, num2=7)

    p1.run()
    p2.run()

    assert p1.artifacts[0].hash_str is not None
    assert p2.artifacts[0].hash_str is not None

    assert p1.artifacts[0].hash_str != p2.artifacts[0].hash_str
    assert p1.artifacts[1].hash_str != p2.artifacts[1].hash_str

    assert p1.artifacts[0].hash_str != p1.artifacts[1].hash_str


def test_replacing_prior_artifact(test_manager):
    """Replacing an artifact should update subsequent computation and hashes."""

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=8, num2=7)

    # p2.artifacts.thing1[0].replace(p1.artifacts.thing1[0].copy())
    p2.artifacts.thing1[0].replace(p1.artifacts.thing1[0].copy())

    p2.run()
    assert p2.outputs.obj == 9
    assert p2.artifacts[1].hash_str == p1.artifacts[1].hash_str

    assert p2.artifacts[1] != p1.artifacts[1]


def test_pipeline_of_pipelines_makes_artifact_copies(test_manager):
    """When pipelines are used as parameters in other pipelines, any artifacts should be copies"""

    @stage(Artifact("thing3"))
    def final_add(prev_value, next_value):
        return prev_value + next_value

    @pipeline
    def add_another_thing(prev_pipe, new_num: int = 11):
        prev = prev_pipe.outputs
        final = final_add(prev, new_num)
        return final

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_another_thing("p2", prev_pipe=p1, new_num=1)

    p2.run()
    assert p2.outputs.obj == 10
    assert p2.outputs.compute.artifacts[0] != p1.outputs
    assert (
        p2.outputs.compute.artifacts[0].compute_hash()[0]
        == p1.outputs.compute_hash()[0]
    )


def test_pipeline_def_w_artifact_replacement(test_manager):
    """A pipeline that uses other pipelines and replaces artifacts within them should work and not break the original pipeline."""

    @pipeline
    def inconsistent_first_nums(pipe_one, pipe_two):
        return pipe_one.outputs, pipe_two.outputs

    @pipeline
    def consistent_first_nums(pipe_one, pipe_two):
        pipe_one.artifacts.thing1[0].replace(pipe_two.artifacts.thing1[0])
        return pipe_one.outputs, pipe_two.outputs

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=8, num2=9)

    p3 = inconsistent_first_nums("p3", p1, p2)
    p3.run()

    assert p3.outputs[0].obj == 9
    assert p3.outputs[1].obj == 17
    assert len(p3.artifacts.thing1) == 2

    p4 = consistent_first_nums("p4", p1, p2)
    p4.run()

    assert p4.outputs[0].obj == 15
    assert p4.outputs[1].obj == 17
    assert len(p4.artifacts.thing1) == 1

    p1.run()
    assert p1.artifacts.thing1[0].obj == 2
    assert p1.outputs.obj == 9


def test_pipeline_copy_retains_hashes(test_manager):
    """Before hash_str became a property there was an issue where hash_strs were sometimes None, which should never be the case"""
    p1 = add_things("p1", num1=2, num2=7)
    p1_copy = p1.copy()
    assert p1.artifacts.thing1[0].hash_str is not None
    assert p1_copy.artifacts.thing1[0].hash_str is not None


def test_pipeline_of_pipelines_first_stage_consolidation(test_manager):
    """When multiple pipelines come together and have similar stages those should be
    merged/replaced with a single one."""

    @pipeline
    def simple_aggregate(pipe1, pipe2):
        return pipe1.outputs, pipe2.outputs

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1, p2)
    assert len(p3.artifacts.thing1) == 1
    assert p3.artifacts.p2.thing1[0] == p3.artifacts.p1.thing1[0]

    p3.run()
    assert p3.outputs[0].obj == 9
    assert p3.outputs[1].obj == 11


# NOTE: not a good idea for now because having a pipeline __eq__ would likely
# also require artifacts to have a DIFFERENT __eq__, and that is very specifically internal id based for other stuff.
# def test_two_pipelines_with_same_params_are_eq(test_manager):
#     """Two pipelines with the exact same parameters should be considered equal"""
#     p1 = add_things("p1", num1=2, num2=7)
#     p2 = add_things("p2", num1=2, num2=9)
#     p3 = add_things("p2", num1=2, num2=9)
#
#     assert p1 != p2
#     assert p2 == p3
#


def test_pipeline_of_pipeline_of_pipelines(test_manager):
    """Recursively grab all pipelines!"""

    @pipeline
    def simple_aggregate(pipe1, pipe2):
        return pipe1.outputs, pipe2.outputs

    @pipeline
    def do_another_aggregate(pipe1, pipe2):
        return pipe1.outputs, pipe2.outputs

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1, p2)
    p4 = do_another_aggregate("p4", p3, p1)
    assert len(p4.pipelines) == 3


def test_pipeline_of_pipelines_includes_previous_pipelines(test_manager):
    """Pipelines that get directly passed into other pipelines should have them
    added to the parent pipeline's .pipelines list."""

    @pipeline
    def simple_aggregate(pipe1, pipe2):
        return pipe1.outputs, pipe2.outputs

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1, p2)
    assert len(p3.pipelines) == 2
    assert p3.pipelines[0].name == "p1"
    assert p3.pipelines[1].name == "p2"


def test_pipeline_of_pipelines_includes_implicit_previous_pipelines(test_manager):
    """Pipelines that get indirectly passed into other pipelines should NOT have them
    added to the parent pipeline's .pipelines list."""
    # TODO: I don't love this logic...

    @pipeline
    def simple_aggregate(art1, art2):
        return art1, art2

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1.outputs, p2.outputs)
    assert len(p3.pipelines) == 0
    # assert p3.pipelines[0].name == "p1"
    # assert p3.pipelines[1].name == "p2"


def test_pipeline_of_pipelines_includes_previous_stages(test_manager):
    """Pipelines that get directly passed into other pipelines should NOT have their
    stages added to the parent pipeline's .stages list. (.stages is specific to the pipeline, can go through .pipelines to get additional stages)
    """

    @pipeline
    def simple_aggregate(pipe1, pipe2):
        return pipe1.outputs, pipe2.outputs

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1, p2)
    print(p3.stages)
    assert len(p3.stages) == 1
    assert len(p3.all_stages) == 4


def test_pipeline_of_pipelines_includes_implicit_previous_stages(test_manager):
    """Pipelines that get indirectly passed into other pipelines should NOT have their
    stages added to the parent pipeline's .stages list. (.stages is specific to the pipeline, can go through .pipelines to get additional stages)
    """

    @pipeline
    def simple_aggregate(art1, art2):
        return art1, art2

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1.outputs, p2.outputs)
    assert len(p3.stages) == 4
    # assert len(p3.stages) == 1
    # assert len(p3.all_stages) == 4


def test_pipeline_of_pipelines_includes_previous_artifacts(test_manager):
    """Pipelines that get directly passed into other pipelines should have their
    artifacts added to the parent pipeline's .artifacts list."""

    @pipeline
    def simple_aggregate(pipe1, pipe2):
        return pipe1.outputs, pipe2.outputs

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1, p2)
    assert len(p3.artifacts) == 4
    artifact_names = [artifact.name for artifact in p3.artifacts]
    print(artifact_names)
    assert artifact_names == ["outputs", "thing2", "thing1", "thing2"]


def test_pipeline_of_pipelines_includes_implicit_previous_artifacts(test_manager):
    """Pipelines that get indirectly passed into other pipelines should have their
    artifacts added to the parent pipeline's .artifacts list."""

    @pipeline
    def simple_aggregate(art1, art2):
        return art1, art2

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1.outputs, p2.outputs)
    assert len(p3.artifacts) == 4
    artifact_names = [artifact.name for artifact in p3.artifacts]
    print(artifact_names)
    # NOTE: the order is different...sure
    assert artifact_names == ["thing2", "thing1", "thing2", "outputs"]


def test_pipeline_of_pipelines_includes_previous_reportables(test_manager):
    """Pipelines that get directly passed into other pipelines should have their
    reportables added to the parent pipeline's .reportables list."""

    @pipeline
    def simple_aggregate(pipe1, pipe2):
        return pipe1.outputs, pipe2.outputs

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1, p2)
    p3.run()
    assert len(p3.reportables) == 4
    # NOTE: different length than implicit? ...I guess??


def test_pipeline_of_pipelines_includes_implicit_previous_reportables(test_manager):
    """Pipelines that get indirectly passed into other pipelines should have their
    reportables added to the parent pipeline's .reportables list."""

    @pipeline
    def simple_aggregate(art1, art2):
        return art1, art2

    p1 = add_things("p1", num1=2, num2=7)
    p2 = add_things("p2", num1=2, num2=9)

    p3 = simple_aggregate("p3", p1.outputs, p2.outputs)
    p3.run()
    assert len(p3.reportables) == 3


def test_pipeline_that_returns_alists(test_manager):
    """A pipeline that returns a artifact tuples should work."""

    @stage(Artifact("things1"), Artifact("things2"))
    def do_multiple_things(a: int = 4):
        return a, a + 5

    @stage(Artifact("things3"), Artifact("things4"))
    def do_more_things(b: int = 6):
        return b, b + 6

    @pipeline
    def things(a, b):
        stage1 = do_multiple_things(a)
        stage2 = do_more_things(b)

        return stage1, stage2

    t = things("t", 4, 5)
    t.run()
    assert t.artifacts.things1[0].obj == 4
    assert t.artifacts.things2[0].obj == 9
    assert t.artifacts.things3[0].obj == 5
    assert t.artifacts.things4[0].obj == 11


def test_artifacts_from_before_stage_depends_should_show_up(test_manager):
    """Artifacts from before a stage with stage dependencies should still
    show up in a pipeline's artifact list."""

    p = run_w_stage_depends("p")
    print(p.outputs.artifacts)
    print(p.outputs.artifact_list())
    assert len(p.artifacts.something) > 0


def test_context_manager_stage_dependencies(test_manager):
    """A stage listed as a dependency of another by putting it in a context
    manager should run before the dependent."""

    @stage(Artifact("unused_thing"))
    def make_thing():
        return 7

    @stage(Artifact("thing"))
    def make_other_thing():
        return 8

    @pipeline
    def do_things():
        stage1 = make_thing()

        with stage1:
            stage2 = make_other_thing().stage

        return stage2.outputs

    t = do_things("t")
    t.run()
    assert t.artifacts.unused_thing[0].computed
    assert t.artifacts.unused_thing[0].obj == 7


def test_context_manager_artifact_dependencies(test_manager):
    """An artifact listed as a dependency of another by putting it in a context
    manager should run its' compute stage before the dependent."""

    @stage(Artifact("unused_thing"))
    def make_thing():
        return 7

    @stage(Artifact("thing"))
    def make_other_thing():
        return 8

    @pipeline
    def do_things():
        artifact_1 = make_thing()

        with artifact_1:
            artifact_2 = make_other_thing()

        return artifact_2

    t = do_things("t")
    t.run()
    assert t.artifacts.unused_thing[0].computed
    assert t.artifacts.unused_thing[0].obj == 7


def test_cacher_load_stage(test_manager):
    """It should be possible to get an artifact in a pipeline just by specifying
    a cacher (e.g. referencing a file that already exists)."""
    return

    @pipeline
    def simply_load():
        thing = JsonCacher(str(Path(test_manager.cache_path) / "test.json")).artifact(
            "thing"
        )
        return thing

    # TODO: create test.json
    s = simply_load()
    s.run()
    assert s.artifacts.thing[0] == dict(hello="world")


def test_reference_to_pipeline_of_pipelines_includes_all_references(test_manager):
    """Loading a pipeline by reference, that involves other pipelines, should correctly
    find previous references of relevant cached artifacts"""
    p1 = add_thingsc("test1", 4, 5)
    p2 = pipeline_of_arts_from_pipelines("test2", p1.artifacts.thing2[0], 3)
    p1.run()
    p2.run()

    assert len(p1.references) == 1
    assert len(p2.references) == 2

    p3 = PipelineFromRef(p2.reference)
    assert len(p3.references) == 2


def test_reference_to_pipeline_of_pipelines_includes_all_arts(test_manager):
    """Loading a pipeline by reference, that involves other pipelines, should correctly
    allow access to _all_ artifacts.
    """
    pass
