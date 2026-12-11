import pytest

import curifactory.experimental as cf


def test_partial_resumes_at_spot_if_errored(test_manager):
    """A partial that errors halfway through should pick up where it left off."""

    num_iterations = 0
    first_call = True

    @cf.stage(cf.Artifact("loop_output", cf.caching.JsonCacher()))
    def process_list(some_list: list):
        nonlocal num_iterations, first_call

        with cf.Partial("partial_loop", cf.caching.JsonCacher()) as my_partial:
            processed = my_partial.init([])
            for i, item in my_partial.progress(enumerate(some_list)):
                num_iterations += 1
                if first_call and i == 3:
                    first_call = False
                    raise Exception("ded")

                processed.append(f"{item} processed")
                my_partial.update(processed)

        assert "3" in my_partial.archived_failures
        print("At end of processed")
        print(processed)
        return processed

    @cf.pipeline
    def run_process_list(the_list: list):
        return process_list(the_list)

    the_pipeline = run_process_list("test", ["a", "b", "c", "d", "e", "f"])
    the_pipeline.run()

    assert num_iterations == 4
    the_pipeline.run()
    assert num_iterations == 7
    print(the_pipeline.outputs)
    assert the_pipeline.outputs.obj == [
        "a processed",
        "b processed",
        "c processed",
        "d processed",
        "e processed",
        "f processed",
    ]


def test_partial_retries_and_then_exits(test_manager):
    """A partial that with specified retries in an error handler, and no continue_on_errors should retry a failing index and then raise up if still failing."""

    num_iterations = 0

    @cf.stage(cf.Artifact("loop_output", cf.caching.JsonCacher()))
    def process_list(some_list: list):
        nonlocal num_iterations

        with cf.Partial("partial_loop", cf.caching.JsonCacher()) as my_partial:
            processed = my_partial.init([])
            for i, item in my_partial.progress(enumerate(some_list)):
                with my_partial.error_handler(retries=10):
                    num_iterations += 1
                    if i == 3:
                        raise Exception("ded")

                    processed.append(f"{item} processed")
                    my_partial.update(processed)

        return processed

    @cf.pipeline
    def run_process_list(the_list: list):
        return process_list(the_list)

    the_pipeline = run_process_list("test", ["a", "b", "c", "d", "e", "f"])
    the_pipeline.run()
    assert not the_pipeline.succeeded

    assert num_iterations == 14


# TODO: test save_every logc

# TODO: test error handling logic

# TODO: test partial is deleted after stage
