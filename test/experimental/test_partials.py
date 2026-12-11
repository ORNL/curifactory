import os

import pytest

import curifactory.experimental as cf


def test_partial_resumes_at_spot_if_errored(clear_filesystem, test_manager):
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


def test_partial_retries_and_then_exits(clear_filesystem, test_manager):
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


def test_partial_retries_and_then_continues_to_end(clear_filesystem, test_manager):
    """A partial with retries and continue_on_errors in the error handler should attempt the
    failing indices again and then run until the end of the loop before raising errors.
    """
    num_iterations = 0

    @cf.stage(cf.Artifact("loop_output", cf.caching.JsonCacher()))
    def process_list(some_list: list):
        nonlocal num_iterations

        with cf.Partial("partial_loop", cf.caching.JsonCacher()) as my_partial:
            processed = my_partial.init([])
            for i, item in my_partial.progress(enumerate(some_list)):
                with my_partial.error_handler(retries=10, continue_on_errors=True):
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

    assert num_iterations == 16


def test_partial_completes_without_raise(clear_filesystem, test_manager):
    """A partial with continue_on_errors and not raise_at_completion
    should suppress all errors and continue the pipeline with the incomplete data.
    """
    num_iterations = 0

    @cf.stage(cf.Artifact("loop_output", cf.caching.JsonCacher()))
    def process_list(some_list: list):
        nonlocal num_iterations

        with cf.Partial(
            "partial_loop", cf.caching.JsonCacher(), raise_at_completion=False
        ) as my_partial:
            processed = my_partial.init([])
            for i, item in my_partial.progress(enumerate(some_list)):
                with my_partial.error_handler(retries=10, continue_on_errors=True):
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
    assert the_pipeline.succeeded

    assert num_iterations == 16
    assert the_pipeline.outputs.obj == [
        "a processed",
        "b processed",
        "c processed",
        "e processed",
        "f processed",
    ]


def test_partial_deletes_after_stage(clear_filesystem, test_manager):
    """The default behavior of a partial cacher should be to delete once the
    containing stage has completed."""
    partial_path = ""

    @cf.stage(cf.Artifact("loop_output", cf.caching.JsonCacher()))
    def process_list(some_list: list):
        nonlocal partial_path

        with cf.Partial("partial_loop", cf.caching.JsonCacher()) as my_partial:
            processed = my_partial.init([])
            partial_path = my_partial.cacher.get_path()
            for i, item in my_partial.progress(enumerate(some_list)):
                processed.append(f"{item} processed")
                my_partial.update(processed)

        return processed

    @cf.pipeline
    def run_process_list(the_list: list):
        return process_list(the_list)

    the_pipeline = run_process_list("test", ["a", "b", "c", "d", "e", "f"])
    the_pipeline.run()

    print(partial_path)
    assert not os.path.exists(partial_path)


def test_partial_only_saves_every(clear_filesystem, test_manager):
    """A partial with specified save_every rate should only run the cacher's save
    function once every that number of iterations."""

    class CounterCacher(cf.caching.JsonCacher):
        def save_obj(self, obj):
            if not hasattr(self, "counter"):
                self.counter = 0
            self.counter += 1

    @cf.stage(cf.Artifact("loop_output", cf.caching.JsonCacher()))
    def process_list(some_list: list):

        with cf.Partial("partial_loop", CounterCacher()) as my_partial:
            processed = my_partial.init([])
            for i, item in my_partial.progress(enumerate(some_list), save_every=10):
                print(i, item)
                if hasattr(my_partial.cacher, "counter"):
                    print(my_partial.cacher.counter)
                processed.append(f"{item} processed")
                my_partial.update(processed)

        return processed

    @cf.pipeline
    def run_process_list(the_list: list):
        return process_list(the_list)

    the_pipeline = run_process_list("test", list(range(100)))
    the_pipeline.run()

    p = the_pipeline.artifacts.loop_output[0].compute._partials[0]
    assert p.cacher.counter == 11  # 10 + the final exit?
