from curifactory.experimental import report
from curifactory.experimental.artifact import Artifact, DBArtifact
from curifactory.experimental.caching import JsonCacher, TrackingDBTableCacher
from curifactory.experimental.pipeline import pipeline
from curifactory.experimental.reporting import JsonReporter
from curifactory.experimental.staging import stage


@stage(Artifact("thing1"))
def get_thing1(start_num: int = 5):
    report(JsonReporter({"start_num": start_num}))
    return start_num


@stage(Artifact("thing2"))
def get_thing2(thing1, next_num: int = 3):
    report(JsonReporter({"next_num": next_num}))
    return thing1 + next_num


@pipeline
def add_things(num1: int = 2, num2: int = 7):
    t1 = get_thing1(num1)
    t2 = get_thing2(t1, num2)
    return t2


example1 = add_things("ex_one", num1=1, num2=2)
example2 = add_things("ex_two", num1=2, num2=3)


@stage(Artifact("thing1", JsonCacher()))
def get_thing1c(start_num: int = 5):
    return start_num


@stage(Artifact("thing2", JsonCacher()))
def get_thing2c(thing1, next_num: int = 3):
    return thing1 + next_num


@pipeline
def add_thingsc(num1: int = 2, num2: int = 7):
    t1 = get_thing1c(num1)
    t2 = get_thing2c(t1, num2)
    return t2


@stage(Artifact("something"))
def a_thing(a):
    return a + 5


@stage(Artifact("somethingB"))
def b_thing(b):
    return b + 2


@pipeline
def run_w_stage_depends(num1: int = 2, num2: int = 6):
    stage1 = a_thing(num1)

    with stage1:
        b = b_thing(num2)

    return b


@pipeline
def db_pipeline(db_path: str):
    db = DBArtifact("db", db_path)

    # a = a_thing(4)
    # a.outputs[0].cacher = TrackingDBTableCacher(db=db)

    a = a_thing(4)

    @stage(
        Artifact(
            "something_table",
            TrackingDBTableCacher(use_db_arg=0, id_cols={"value": "int"}),
        )
    )
    def db_a_thing(db, a):
        rel = db.sql(f"SELECT {a} AS value")
        return rel

    a_db = db_a_thing(db, a)

    return a_db


@pipeline
def pipeline_of_pipelines(prev_pipeline: add_things, final_num: int):
    prev_out = prev_pipeline.outputs
    final_out = get_thing2(prev_out, final_num)
    return final_out


@pipeline
def pipeline_of_arts_from_pipelines(prev_artifact: Artifact, final_num: int):
    final_out = get_thing2(prev_artifact, final_num)
    return final_out
