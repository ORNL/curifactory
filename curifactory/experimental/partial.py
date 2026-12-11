"""A pseudo-sub-stage artifact that allows caching progress within the stage.

This allows for long-running loops to pick up where they leave off if an error
occurs.
"""

from __future__ import annotations

import traceback
from collections.abc import Iterator
from typing import Any

import curifactory.experimental as cf


class Partial:
    def __init__(
        self,
        name: str,
        cacher: cf.caching.Cacheable,
        delete_after_stage: bool = True,
        raise_at_completion: bool = True,
    ):
        self.name = name
        self.cacher = cacher

        self.retrying: bool = False
        """An flag that your code can check for to change behavior on retries."""
        self.retry_count: int = -1
        """Indicates the current retry counter for this iteration, you can use
        this to change behavior."""

        self.obj: Any = None

        self.failures: dict = {}
        self.archived_failures: dict = {}
        self.successful_indices: list[int] = []
        self.current_index: int = None
        self.current_item: Any = None
        self.current_iterator: Iterator = None

        self._iters_since_save: int = 0
        self.save_every: int = 1
        self.retry: int = 0
        self.continue_on_errors: bool | list[type] = True
        """If False, or an exception type not within the list specified, immediately raise."""
        # TODO: shouldn't be necessary, no reason to not just let user
        # themselves wrap their iterator with tqdm, should still work the same
        # self.use_tqdm: bool = True
        # self.tqdm_args: dict = None

        self.raise_at_completion: bool = raise_at_completion
        """If any exceptions were raised inside the context manager, actually raise them at the end.
        If set to False, continue execution regardless of errors."""
        self.delete_after_stage: bool = delete_after_stage
        """Remove cached data when stage is completed. In theory, if the stage has completed,
        this partial cacher should no longer be necessary, so True by default."""

        # used to "mimic" an artifact, only needed to shadow these for the
        # cacher's sake.
        manager = cf.get_manager()
        self.context = manager.current_pipeline_run
        self.compute = manager.current_stage
        self.hash_str = self.compute.hash_str
        self.db_id = None
        self.computed = False

        self.cacher.artifact = self
        # self.cacher.extra_metadata["is_partial"] = True
        # self.cacher.extra_metadata["current_index"] = -1
        # self.cacher.extra_metadata["successful_indices"] = self.successful_indices
        # self.cacher.extra_metadata["failures"] = self.failures
        # self.cacher.extra_metadata["failures"] = self.failures

        # add this partial to the stage so it can delete at the end if
        # appropriate
        if self.compute is not None:
            self.compute._partials.append(self)

    def compute_hash(self) -> tuple[str, dict[str, dict[str, Any]]]:
        """Just mimic artifact's approach."""
        return self.compute.compute_hash()

    def init(self, default: Any = None) -> Any:
        cf.get_manager().logger.info(
            f"Initializing partial progress cacher '{self.name}' at {self.cacher.get_path()}"
        )
        # load logic for cacher, otherwise set obj to default
        if self.cacher.check():
            self.obj = self.cacher.load()
            self.successful_indices = self.cacher.extra_metadata["successful_indices"]
            self.failures = self.cacher.extra_metadata["failures"]
            self.archived_failures = self.cacher.extra_metadata["archived_failures"]

            # any previous failures we add to archived failures so it's not
            # automatically assumed to fail again (allow a form of retry on
            # resume)
            for key, value in self.failures.items():
                if key in self.archived_failures:
                    self.archived_failures[key].extend(value)
                else:
                    self.archived_failures[key] = value
            # reset failures for this run
            self.failures = {}
            print(f"Restarting with initial object of {self.obj}")
            print("Archived failures:")
            print(self.archived_failures)
            print(self.failures)

        else:
            self.obj = default
            self.successful_indices = []
            self.failures = {}
        self.current_index = -1
        return self.obj

    def update(self, obj: Any) -> None:
        self.obj = obj
        # TODO: check current_index vs save_every to determine whether to save
        # or not

        # (if we get to this point it's prob a success?)
        self.successful_indices.append(self.current_index)
        # TODO: if this index _was_ in failures, move to archived_failures

        self._iters_since_save += 1
        if self._iters_since_save >= self.save_every:
            self._save()
            self._iters_since_save = 0

    def progress(
        self,
        internal_iterator: Iterator,
        retry: int = 0,
        continue_on_errors: bool | list[type] = False,
        save_every: int = 1,
    ) -> Iterator:
        """wrap iterator with this iterator!"""
        self.retry = retry
        self.continue_on_errors = continue_on_errors
        self.save_every = save_every
        self._iters_since_save = 0
        self.current_iterator = enumerate(internal_iterator)
        return self  # TODO: can I just return self?

    def __iter__(self):
        return self

    def __next__(self):
        print("Inside next")
        print(self.current_iterator)
        # TODO: check for completion of inner iterator
        determined_next_item = False

        # in theory when we hit the end of the sub iterator that should
        # automatically raise out of this iterator correctly?
        while not determined_next_item:
            self.retrying = False
            if self.current_index == -1:
                self.current_index, self.current_item = next(self.current_iterator)
            # skip items we've already computed over successfully
            if self.current_index in self.successful_indices:
                self.current_index, self.current_item = next(self.current_iterator)
            elif self.current_index in self.failures:
                if self.retry > 0:
                    # if we still have retries left, return previous
                    # current_item again
                    if self.retry_count < self.retry:
                        self.retrying = True
                        self.retry_count += 1
                        determined_next_item = True
                    elif self.retry_count >= self.retry:
                        # if we have no more retries, just move on
                        self.current_index, self.current_item = next(
                            self.current_iterator
                        )
                        self.retry_count = 0
                else:
                    self.current_index, self.current_item = next(self.current_iterator)
            else:
                determined_next_item = True
        print(self.current_index, self.current_item)
        return self.current_item

    def _save(self):
        self.cacher.extra_metadata["is_partial"] = True
        self.cacher.extra_metadata["current_index"] = self.current_index
        self.cacher.extra_metadata["successful_indices"] = self.successful_indices
        self.cacher.extra_metadata["failures"] = self.failures
        self.cacher.extra_metadata["archived_failures"] = self.archived_failures
        self.cacher.save(self.obj)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, tb):
        print("Inside exit")
        if exc_type is None:
            # indicating we've completed the loop successfully
            self._save()
            cf.get_manager().logger.info(
                f"Completed partial progress cacher '{self.name}'"
            )

            # check if we're supposed to raise any previously raised errors
            if self.raise_at_completion and len(self.failures) > 0:
                raise Exception("Many exceptions")
        else:
            # an error happened!
            print("An error did happen")
            print(exc_type.__name__, exc_value, traceback.format_tb(tb))
            cf.get_manager().logger.error(
                f"Error in iteration {self.current_index} of {self.name} partial - {exc_type.__name__}: {exc_value}"
            )
            if self.current_index not in self.failures:
                # note that I'm converting the index to string because when you
                # reload from json (the cacher metadata) they get converted to
                # strings anyways, doesn't seem like you can have integer keys
                self.failures[str(self.current_index)] = []
            self.failures[str(self.current_index)].append(
                [str(exc_type), str(exc_value), str(tb)]
            )

            if (
                isinstance(self.continue_on_errors, bool) and self.continue_on_errors
            ) or (
                isinstance(self.continue_on_errors, list)
                and exc_type in self.continue_on_errors
            ):
                # log error, return None to continue along
                print("We'll continue merrily along though, no concerns here!")
                return True
            else:
                # this is an error that's supposed to actually raise, so save stuff
                # first
                self._save()

    def error_handler(self):
        # TODO: make a single instance and return, otherwise this runs every
        # loop
        return SubErrorHandler(self)


class SubErrorHandler:
    def __init__(self, parent):
        self.parent = parent

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, tb):
        print("Inside sub exit")
        if exc_type is None:
            return True
            # # indicating we've completed the loop successfully
            # self._save()
            # cf.get_manager().logger.info(f"Completed partial progress cacher '{self.name}'")
            #
            # # check if we're supposed to raise any previously raised errors
            # if self.raise_at_completion and len(self.failures) > 0:
            #     raise Exception("Many exceptions")
        else:
            # an error happened!
            print("An error did happen")
            print(exc_type.__name__, exc_value, traceback.format_tb(tb))
            cf.get_manager().logger.error(
                f"Error in iteration {self.parent.current_index} of {self.parent.name} partial - {exc_type.__name__}: {exc_value}"
            )
            if self.parent.current_index not in self.parent.failures:
                self.parent.failures[self.parent.current_index] = []
            self.parent.failures[self.parent.current_index].append(
                (str(exc_type), str(exc_value), str(tb))
            )

            if (
                isinstance(self.parent.continue_on_errors, bool)
                and self.parent.continue_on_errors
            ) or (
                isinstance(self.parent.continue_on_errors, list)
                and exc_type in self.parent.continue_on_errors
            ):
                # log error, return None to continue along
                print("We'll continue merrily along though, no concerns here!")
                return True
            # else:
            #     # this is an error that's supposed to actually raise, so save stuff
            #     # first
            #     self._save()
            #
            #
