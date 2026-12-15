import random
from typing import Any, Callable, Optional, Tuple

from modmex_lambda.dependencies import DependencyResolver
from modmex_lambda.stream.events.sqs import from_sqs
from modmex_lambda.stream.irules_registry import IRulesRegistry
from modmex_lambda.stream.sources.base import SourceHandler


RETRY_LATER_ATTRIBUTE = 'modmex-retry-later'


class SqsSource(SourceHandler):
    """``retry_later_requeue``: a record whose step raised ``RetryLater`` is sent to its queue again as a new message,
    delayed a random number of seconds within ``retry_later_delay``, and counts as processed. Waiting on a lock then never
    spends the queue's ``maxReceiveCount`` (meant for errors), and records that lost the same lock don't all come back at
    the same moment. The copy keeps the body and the message attributes and counts its requeues in the
    ``modmex-retry-later`` attribute; after ``retry_later_limit`` of them, or when sending fails, the record goes back as
    a batch item failure as without requeue. The function needs ``sqs:SendMessage`` on its queue."""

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
        retry_later_requeue: bool = False,
        retry_later_delay: Tuple[int, int] = (5, 60),
        retry_later_limit: int = 30,
        sqs_client: Any = None,
    ) -> None:
        self.retry_later_requeue = retry_later_requeue
        self.retry_later_delay = retry_later_delay
        self.retry_later_limit = retry_later_limit
        self._sqs_client = sqs_client
        super().__init__(
            from_sqs,
            registry,
            concurrency=concurrency,
            on_next=on_next,
            on_error=on_error,
            on_completed=on_completed,
            on_fault=on_fault,
            raise_on_error=raise_on_error,
            report_batch_item_failures=report_batch_item_failures,
            retry_faults=retry_faults,
            item_identifier=lambda record: record.get('messageId'),
            logger=logger,
            dependency_resolver=dependency_resolver,
        )


    @property
    def sqs_client(self):
        if self._sqs_client is None:
            import boto3
            self._sqs_client = boto3.client('sqs')
        return self._sqs_client

    def _later(self, records: list) -> list:
        if not self.retry_later_requeue:
            return records
        back = []
        for record in records:
            if not record or not self._requeue(record):
                back.append(record)
        return back

    def _requeue(self, record: dict) -> bool:
        attributes = {
            name: _attribute(value)
            for name, value in (record.get('messageAttributes') or {}).items()
        }
        count = int(attributes.get(RETRY_LATER_ATTRIBUTE, {}).get('StringValue') or 0)
        if count >= self.retry_later_limit or not record.get('eventSourceARN'):
            return False
        attributes[RETRY_LATER_ATTRIBUTE] = {'DataType': 'Number', 'StringValue': str(count + 1)}
        low, high = self.retry_later_delay
        try:
            self.sqs_client.send_message(
                QueueUrl=_queue_url(record['eventSourceARN']),
                MessageBody=record['body'],
                DelaySeconds=random.randint(low, high),
                MessageAttributes=attributes,
            )
        except Exception as err:  # pylint: disable=broad-except
            self.logger.warning(f"Retry later: {record.get('messageId')} could not be sent again ({err!r})")
            return False
        return True


def _queue_url(arn: str) -> str:
    # arn:aws:sqs:<region>:<account>:<name>
    _, partition, _, region, account, name = arn.split(':', 5)
    domain = 'amazonaws.com.cn' if partition == 'aws-cn' else 'amazonaws.com'
    return f'https://sqs.{region}.{domain}/{account}/{name}'


def _attribute(value: dict) -> dict:
    # A Lambda record spells message attributes in camelCase; SendMessage takes them capitalized.
    kept = {'DataType': value.get('dataType') or value.get('DataType') or 'String'}
    for lambda_key, api_key in (('stringValue', 'StringValue'), ('binaryValue', 'BinaryValue')):
        found = value.get(lambda_key, value.get(api_key))
        if found is not None:
            kept[api_key] = found
    return kept


def sqs_source(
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
    retry_later_requeue: bool = False,
    retry_later_delay: Tuple[int, int] = (5, 60),
    retry_later_limit: int = 30,
    sqs_client: Any = None,
):
    return SqsSource(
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
        retry_later_requeue=retry_later_requeue,
        retry_later_delay=retry_later_delay,
        retry_later_limit=retry_later_limit,
        sqs_client=sqs_client,
    )
