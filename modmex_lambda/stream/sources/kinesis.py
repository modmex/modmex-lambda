from typing import Callable, Optional

from modmex_lambda.dependencies import DependencyResolver
from modmex_lambda.stream.events.kinesis import from_kinesis
from modmex_lambda.stream.irules_registry import IRulesRegistry
from modmex_lambda.stream.sources.base import SourceHandler


class KinesisSource(SourceHandler):
    def __init__(
        self,
        registry: IRulesRegistry,
        *,
        concurrency: bool = True,
        on_next: Optional[Callable] = None,
        on_error: Optional[Callable] = None,
        on_completed: Optional[Callable] = None,
        on_fault: Optional[Callable] = None,
        raise_on_error: bool = True,
        report_batch_item_failures: bool = True,
        retry_faults: bool = False,
        logger: Optional[object] = None,
        dependency_resolver: Optional[DependencyResolver] = None,
    ) -> None:
        super().__init__(
            from_kinesis,
            registry,
            concurrency=concurrency,
            on_next=on_next,
            on_error=on_error,
            on_completed=on_completed,
            on_fault=on_fault,
            raise_on_error=raise_on_error,
            report_batch_item_failures=report_batch_item_failures,
            retry_faults=retry_faults,
            item_identifier=lambda record: (record.get('kinesis') or {}).get('sequenceNumber'),
            logger=logger,
            dependency_resolver=dependency_resolver,
        )


def kinesis_source(
    registry: IRulesRegistry,
    *,
    concurrency: bool = True,
    on_next: Optional[Callable] = None,
    on_error: Optional[Callable] = None,
    on_completed: Optional[Callable] = None,
    on_fault: Optional[Callable] = None,
    raise_on_error: bool = True,
    report_batch_item_failures: bool = True,
    retry_faults: bool = False,
    logger: Optional[object] = None,
    dependency_resolver: Optional[DependencyResolver] = None,
):
    return KinesisSource(
        registry,
        concurrency=concurrency,
        on_next=on_next,
        on_error=on_error,
        on_completed=on_completed,
        on_fault=on_fault,
        raise_on_error=raise_on_error,
        report_batch_item_failures=report_batch_item_failures,
        retry_faults=retry_faults,
        logger=logger,
        dependency_resolver=dependency_resolver,
    )
