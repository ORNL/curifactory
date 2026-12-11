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
    try:
        the_pipeline.run()
    except Exception:
        pass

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


# TODO: test save_every logc

# TODO: test error handling logic

# TODO: test partial is deleted after stage
