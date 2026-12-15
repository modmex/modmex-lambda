from functools import wraps
from typing import Callable, Optional, TypeVar, Generic, List
from modmex_lambda.dependencies import (
    DependencyResolver,
    default_dependency_resolver,
)
from modmex_lambda.logging import Logger
from modmex_lambda.stream.irules_registry import IRulesRegistry
from modmex_lambda.stream.runner import RunResult, run
from modmex_lambda.stream.utils.contracts import Uow, Event
from modmex_lambda.stream.utils.faults import RetryLater
from modmex_lambda.stream.utils.resubmit import RESUBMIT_KEY

S = TypeVar('S', bound=dict)
E = TypeVar('E', bound=Event)

class SourceHandler(Generic[S, E]):
    """Parses a Lambda event into units of work and runs the registry over them.

    ``report_batch_item_failures`` (on by default in the SQS, Kinesis and DynamoDB sources): answer AWS with ``{"batchItemFailures": [...]}`` (the event source mapping needs
    ``FunctionResponseTypes: [ReportBatchItemFailures]``) instead of failing the whole invocation. A record is reported when
    an unexpected error stopped a pipeline on it (every record of the batch when the error doesn't say which one). Handled
    faults are already published as fault events and are not retried, unless ``retry_faults`` is set: then their records
    come back too, and every rule runs on them again.

    A step that raises ``RetryLater`` (its work can't run now: a lock another invocation holds) sends its record back
    with no fault and no error logged, whatever ``retry_faults`` says; where nothing reads batch item failures (no
    reporting, or a resubmission) it is a fault like any other. Nothing is raised either way.

    An event with ``{"resubmit": {"pipeline": "<rule id>"}}`` next to its records (see ``resubmission``) runs only that rule,
    with the marker on each unit of work (a new fault names the one it retried). A resubmission is invoked directly, with no
    queue to read batch item failures: an unexpected error always fails the invocation, whatever ``raise_on_error`` says.
    """
    def __init__(
        self,
        parser: Callable[[S], List[Uow[E]]], # return U
        registry: IRulesRegistry,
        *,
        concurrency: bool = True,
        on_next: Optional[Callable] = None,
        on_error: Optional[Callable] = None,
        on_completed: Optional[Callable] = None,
        on_fault: Optional[Callable] = None,
        raise_on_error: bool = True,
        report_batch_item_failures: bool = False,
        retry_faults: bool = False,
        item_identifier: Optional[Callable[[dict], str]] = None,
        logger: Optional[object] = None,
        dependency_resolver: Optional[DependencyResolver] = None,
    ) -> None:
        if report_batch_item_failures and item_identifier is None:
            raise ValueError("This source can't report batch item failures: it has no item identifier")
        self.parser = parser
        self.registry = registry
        self.concurrency = concurrency
        self.on_next = on_next
        self.on_error = on_error
        self.on_completed = on_completed
        self.on_fault = on_fault
        self.raise_on_error = raise_on_error
        self.report_batch_item_failures = report_batch_item_failures
        self.retry_faults = retry_faults
        self.item_identifier = item_identifier
        self.logger = logger or Logger()
        self.dependency_resolver = dependency_resolver or default_dependency_resolver()
        self.registry.bind(self.dependency_resolver)

    def __call__(self, handler: Callable):
        @wraps(handler)
        def wrapper(event: S, context):
            answer = self.handle(event, context)
            response = handler(event, context)
            if self.report_batch_item_failures:
                return {**(response if isinstance(response, dict) else {}), **answer}
            return response
        return wrapper

    def handle(self, event: S, context):
        units = self.parser(event)
        marker = self._resubmission(event)
        if marker:
            units = [{**unit, RESUBMIT_KEY: marker} for unit in units]
        result = self._run(units, [marker["pipeline"]] if marker else None, resubmitted=bool(marker))
        if not self.report_batch_item_failures:
            return {"statusCode": 200}
        return {"batchItemFailures": self._failures(units, result)}

    def _run(self, units: List[Uow[E]], pipelines=None, resubmitted: bool = False) -> RunResult:
        return run(
            units,
            self.registry,
            opt={
                "logger": self.logger,
            },
            on_next=self.on_next,
            on_error=self.on_error,
            on_completed=self.on_completed,
            concurrency=self.concurrency,
            on_fault=self.on_fault,
            # Reported failures go back to the source record by record: nothing to raise. A resubmission has no source to
            # read them, so it raises and its caller sees the error.
            raise_on_error=resubmitted or (self.raise_on_error and not self.report_batch_item_failures),
            pipelines=pipelines,
            give_back=self.report_batch_item_failures and not resubmitted,
        )

    def _later(self, records: list) -> list:
        """The records of a RetryLater: the ones returned go back to the source as batch item failures. A source that can
        send a record back another way (SqsSource with ``retry_later_requeue``) returns only those it couldn't."""
        return records

    @staticmethod
    def _resubmission(event: S):
        return event.get(RESUBMIT_KEY) if isinstance(event, dict) else None

    def _failures(self, units: List[Uow[E]], result: RunResult) -> list[dict]:
        failed: list[dict] = []
        for pipeline_id, err in result.errors:
            self.logger.error(f"Pipeline {pipeline_id} stopped: {err!r}")
            uow = getattr(err, "uow", None)
            # Without the unit of work, the records after the failure were never processed: all of them come back.
            failed.extend(_records(uow) if uow else [unit.get("record") for unit in units])
        if self.retry_faults:
            for uow in result.faulted:
                failed.extend(_records(uow))
        later: list[dict] = []
        for uow, err in result.retried:
            self.logger.info(f"Pipeline {uow.get('pipeline')}: retry later ({err})")
            later.extend(_records(uow))
        # A record that comes back anyway (an error or a fault on another rule) is not handed to _later as well.
        coming_back = {self.item_identifier(record) for record in failed if record}
        failed.extend(self._later([record for record in later if not record or self.item_identifier(record) not in coming_back]))
        failed.extend(record for record in later if record and self.item_identifier(record) in coming_back)
        identifiers = []
        for record in failed:
            identifier = self.item_identifier(record) if record else None
            if not identifier:
                # A failure AWS can't be told about would count as processed: the whole invocation fails instead.
                raise RuntimeError("A failed record has no item identifier: the whole batch is retried")
            if identifier not in identifiers:
                identifiers.append(identifier)
        return [{"itemIdentifier": identifier} for identifier in identifiers]


def _records(uow: dict) -> list:
    if "batch" in uow:
        return [unit.get("record") for unit in uow["batch"]]
    return [uow.get("record")]
