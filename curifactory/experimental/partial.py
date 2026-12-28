"""A pseudo-sub-stage artifact that allows caching progress within the stage.

This allows for long-running loops to pick up where they leave off if an error
occurs.
"""

from __future__ import annotations

import traceback
from collections.abc import Iterator
from types import TracebackType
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
        self.retry_count: int = 0
        """Indicates the current retry counter for this iteration, you can use
        this to change behavior."""

        self.obj: Any = None

        self.failures: dict = {}
        self._failure_exceptions: list[Exception] = (
            []
        )  # this stores the actual exception classes/objects
        self.archived_failures: dict = {}
        self.successful_indices: list[int] = []
        self.current_index: int = None
        self.current_item: Any = None
        self.current_iterator: Iterator = None

        self._iters_since_save: int = 0
        self.save_every: int = 1
        self.retries: int = 0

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

        self.handler = SubErrorHandler(self)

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
            # TODO: we could solve failures having string indices by converting
            # here, rather than converting indices to strings everywhere else.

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

    def progress(self, internal_iterator: Iterator, save_every: int = 1) -> Iterator:
        """wrap iterator with this iterator!"""
        self.save_every = save_every
        self._iters_since_save = 0
        self.current_iterator = enumerate(internal_iterator)
        return self

    def __iter__(self):
        return self

    def __next__(self):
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
            elif str(self.current_index) in self.failures:
                if self.retries > 0:
                    # if we still have retries left, return previous
                    # current_item again
                    if self.retry_count < self.retries:
                        self.retrying = True
                        self.retry_count += 1
                        cf.get_manager().logger.info(
                            f"Partial {self.name} retrying iteration {self.current_index} ({self.retry_count} of {self.retries})"
                        )
                        determined_next_item = True
                    elif self.retry_count >= self.retries:
                        # if we have no more retries, just move on
                        self.current_index, self.current_item = next(
                            self.current_iterator
                        )
                        self.retry_count = 0
                else:
                    self.current_index, self.current_item = next(self.current_iterator)
            else:
                determined_next_item = True
        # print(self.current_index, self.current_item, self.retries, self.retrying, self.retry_count)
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

    def __exit__(self, exc_type: type, exc_value: Exception, tb: TracebackType):
        if exc_type is None:
            # indicating we've completed the loop successfully
            self._save()
            cf.get_manager().logger.info(
                f"Completed partial progress cacher '{self.name}'"
            )

            # check if we're supposed to raise any previously raised errors
            if self.raise_at_completion and len(self.failures) > 0:
                raise ExceptionGroup(
                    f"Partial '{self.name}' inner errors", self._failure_exceptions
                )
        else:
            # an error happened!
            cf.get_manager().logger.error(
                f"Error computing partial {self.name} in iteration {self.current_index} - {exc_type.__name__}: {exc_value}"
            )
            # note that I'm converting the index to string because when you
            # reload from json (the cacher metadata) they get converted to
            # strings anyways, doesn't seem like you can have integer keys
            if str(self.current_index) not in self.failures:
                self.failures[str(self.current_index)] = []
            # TODO: I bet this is adding the error twice if you're also using
            # the suberrorhandler
            self.failures[str(self.current_index)].append(
                [str(exc_type.__name__), str(exc_value), traceback.format_tb(tb)]
            )
            self._save()

            self._failure_exceptions.append(exc_value)
            raise ExceptionGroup(
                f"Partial '{self.name}' inner errors", self._failure_exceptions
            )

    def error_handler(
        self, retries: int = 0, continue_on_errors: bool | list[type] = False
    ) -> SubErrorHandler:
        """Get a context manager that gracefully handles/continues on from errors.

        This context manager is meant to be used on the inner loop portion of the
        ``progress`` iterator.

        Example:
            .. code-block:: python

            for thing in my_partial.progress(things):
                with my_partial.error_handler(retries=2, continue_on_errors=[requests.exceptions.HTTPError]):
                    # internal loop iteration that might break
                    ...
                    my_partial.update(...)

        Args:
            retries (int): The number of times to re-run the same iteration
                through the internal loop if it errors. The default of ``0`` won't
                retry at all.
            continue_on_errors (bool | list[type]): Whether (or specific set of
                exception types) to ignore exceptions raised in the wrapped code.
                Exceptions get logged to the Partial's ``failures`` attribute, and if
                the Partial's ``raise_at_completion`` is ``True`` (the default), those
                exceptions will be raised at the very end, after all iterations have
                completed. This is useful for trying to cache as many successful
                iterations as possible. Retries, if nonzero, will still be conducted
                regardless of whether this is set or not. If ``False``, as soon as any
                retries (if applicable) complete and still fail, the context manager
                will immediately exit/raise the error.

        NOTE: if ``continue_on_errors`` is ``True`` and Partial's ``raise_at_completion``
        is ``False``, errors are entirely suppressed and the pipeline will continue to execute
        with incomplete data.
        """
        self.retries = retries
        self.handler.continue_on_errors = continue_on_errors

        # so if continue_on_errors is True and raise_at_completion is False, the
        # code _will_ entirely suppress errors.

        return self.handler


class SubErrorHandler:
    """This class gets used for collecting/continuing on from inner iteration errors, as
    well as _enabling_ retries."""

    def __init__(self, parent):
        self.parent = parent
        self.continue_on_errors: bool | list[type] = True
        """If False, or an exception type not within the list specified, immediately raise."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type: type, exc_value: Exception, tb: TracebackType):

        # TODO: logic comparing continue_on_errors and retries

        if exc_type is None:
            # no errors, continue as usual
            return True
        else:

            # first record the error
            self.parent._failure_exceptions.append(exc_value)
            cf.get_manager().logger.error(
                f"Error in iteration {self.parent.current_index} of {self.parent.name} partial - {exc_type.__name__}: {exc_value}"
            )
            # note that I'm converting the index to string because when you
            # reload from json (the cacher metadata) they get converted to
            # strings anyways, doesn't seem like you can have integer keys
            if str(self.parent.current_index) not in self.parent.failures:
                self.parent.failures[str(self.parent.current_index)] = []
            self.parent.failures[str(self.parent.current_index)].append(
                [str(exc_type.__name__), str(exc_value), traceback.format_tb(tb)]
            )

            # special handling for keyboardinterrupt, we shouldn't ignore those
            if not isinstance(exc_type, KeyboardInterrupt):
                # we suppress the error under two conditions:
                # 1. continue_on_errors is true and/or includes the exception type
                #   (user wants to either go through all iterations caching as much
                #   data as possible before raising on outer context manager
                #   completion, or missing data simply not mattering and continuing)
                # 2. retries is > 0 and retry_count < retries
                #   (user wants to retry first instead of simply exiting on first
                #   error)
                if (
                    (
                        isinstance(self.continue_on_errors, bool)
                        and self.continue_on_errors
                    )
                    or (
                        isinstance(self.continue_on_errors, list)
                        and exc_type in self.continue_on_errors
                    )
                    or (
                        self.parent.retries > 0
                        and self.parent.retry_count < self.parent.retries
                    )
                ):
                    return True

            # otherwise, we let the error propagate upwards to the outer context
            # manager (it should handle saving and being graceful and all)
