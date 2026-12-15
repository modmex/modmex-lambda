import json
from unittest.mock import MagicMock

import pytest
from reactivex import operators as ops

import modmex_lambda.stream.runner as runner_module
from modmex_lambda.stream.events.dynamodb import to_dynamodb_records
from modmex_lambda.stream.events.kinesis import to_kinesis_records
from modmex_lambda.stream.events.sqs import from_sqs, to_sqs_records
from modmex_lambda.stream.flavors.task import Task
from modmex_lambda.stream.rules_registry import RulesRegistry
from modmex_lambda.stream.sources.dynamodb import DynamoDBSource
from modmex_lambda.stream.sources.kinesis import KinesisSource
from modmex_lambda.stream.sources.base import SourceHandler
from modmex_lambda.stream.sources.sqs import SqsSource, sqs_source
from modmex_lambda.stream.utils.faults import RetryLater, format_fault
from modmex_lambda.stream.utils.print import print_end, print_start
from modmex_lambda.stream.utils.resubmit import resubmission, resubmission_target


@pytest.fixture(autouse=True)
def no_fault_publishing(monkeypatch):
    monkeypatch.setattr(runner_module, 'flush_faults', lambda opt: None)


def messages(*names):
    return to_sqs_records([{'body': json.dumps({'type': 'thing-created', 'name': name})} for name in names])


def task(rule_id, execute):
    return Task({'id': rule_id, 'event_type': 'thing-created', 'execute': execute})


def failing_on(name):
    def execute(uow, _task):
        if uow['event']['name'] == name:
            raise RuntimeError(f'{name} failed')
        return 'done'
    return execute


class BuggyFlavor:
    """A step outside ``faulty``: its error stops the pipeline and doesn't say which record."""
    id = 'buggy'

    def __call__(self, source):
        def handle(uow):
            if uow['event']['name'] == 'b':
                raise KeyError('missing_field')
            return uow
        return source.pipe(ops.map(handle))


class KnownBuggyFlavor(BuggyFlavor):
    """A step that fails and says on which unit of work."""
    id = 'known-buggy'

    def __call__(self, source):
        def handle(uow):
            if uow['event']['name'] == 'b':
                err = KeyError('missing_field')
                err.uow = uow
                raise err
            return uow
        return source.pipe(ops.map(handle))


def test_a_handled_fault_is_published_and_not_retried():
    faults = []
    source = SqsSource(
        RulesRegistry().registry(task('first', failing_on('b'))),
        concurrency=False,
        on_fault=faults.append,
        report_batch_item_failures=True,
    )
    assert source.handle(messages('a', 'b', 'c'), None) == {'batchItemFailures': []}
    assert [err.uow['event']['name'] for err in faults] == ['b']


@pytest.mark.parametrize('concurrency', [False, True])
def test_with_retry_faults_only_the_faulted_records_come_back(concurrency):
    source = SqsSource(
        RulesRegistry().registry(task('first', failing_on('b')), task('second', failing_on('c'))),
        concurrency=concurrency,
        report_batch_item_failures=True,
        retry_faults=True,
    )
    answer = source.handle(messages('a', 'b', 'c'), None)
    assert sorted(item['itemIdentifier'] for item in answer['batchItemFailures']) == [
        '00000000-0000-0000-0000-000000000001',
        '00000000-0000-0000-0000-000000000002',
    ]


def test_an_unexpected_error_that_doesnt_say_where_sends_the_whole_batch_back_without_raising():
    errors = []
    source = SqsSource(
        RulesRegistry().registry(BuggyFlavor()),
        concurrency=False,
        on_error=lambda pipeline_id, err: errors.append(pipeline_id),
        report_batch_item_failures=True,
    )
    answer = source.handle(messages('a', 'b', 'c'), None)
    assert [item['itemIdentifier'][-1] for item in answer['batchItemFailures']] == ['0', '1', '2']
    assert errors == ['buggy']


def test_an_unexpected_error_on_a_known_record_sends_back_only_that_record():
    source = SqsSource(RulesRegistry().registry(KnownBuggyFlavor()), concurrency=False, report_batch_item_failures=True)
    answer = source.handle(messages('a', 'b', 'c'), None)
    assert answer == {'batchItemFailures': [{'itemIdentifier': '00000000-0000-0000-0000-000000000001'}]}


def test_sqs_kinesis_and_dynamodb_report_by_default():
    assert SqsSource(RulesRegistry()).report_batch_item_failures
    assert KinesisSource(RulesRegistry()).report_batch_item_failures
    assert DynamoDBSource(RulesRegistry()).report_batch_item_failures


def test_with_reporting_turned_off_an_unexpected_error_still_fails_the_invocation():
    source = SqsSource(RulesRegistry().registry(BuggyFlavor()), concurrency=False, report_batch_item_failures=False)
    with pytest.raises(KeyError):
        source.handle(messages('a', 'b'), None)


def test_the_decorated_handler_answers_with_its_response_and_the_failures():
    @sqs_source(
        RulesRegistry().registry(task('first', failing_on('a'))),
        concurrency=False,
        report_batch_item_failures=True,
        retry_faults=True,
    )
    def handler(_event, _context):
        return {'statusCode': 200}

    assert handler(messages('a'), None) == {
        'statusCode': 200,
        'batchItemFailures': [{'itemIdentifier': '00000000-0000-0000-0000-000000000000'}],
    }


def test_kinesis_and_dynamodb_report_their_sequence_numbers():
    kinesis = KinesisSource(RulesRegistry().registry(BuggyFlavor()), concurrency=False, report_batch_item_failures=True)
    event = to_kinesis_records([{'type': 'thing-created', 'name': name} for name in ('a', 'b')])
    assert kinesis.handle(event, None) == {'batchItemFailures': [{'itemIdentifier': '0'}, {'itemIdentifier': '1'}]}

    dynamodb = DynamoDBSource(RulesRegistry().registry(BuggyFlavor()), concurrency=False, report_batch_item_failures=True)
    event = to_dynamodb_records([{
        'timestamp': 1548967022,
        'keys': {'pk': '1', 'sk': 'thing'},
        'newImage': {'pk': '1', 'sk': 'thing', 'discriminator': 'thing', 'name': 'b'},
    }])
    assert dynamodb.handle(event, None) == {'batchItemFailures': [{'itemIdentifier': '0'}]}


def test_a_source_without_item_identifiers_cant_report_failures():
    with pytest.raises(ValueError):
        SourceHandler(lambda event: [], RulesRegistry(), report_batch_item_failures=True)


def test_a_resubmission_runs_only_the_rule_that_failed():
    ran = []

    def recording(rule_id):
        def execute(uow, _task):
            ran.append(rule_id)
        return execute

    source = SqsSource(
        RulesRegistry().registry(task('first', recording('first')), task('second', recording('second'))),
        concurrency=False,
    )
    event = {**messages('a'), 'resubmit': {'pipeline': 'second', 'fault_id': 'f1'}}
    source.handle(event, None)
    assert ran == ['second']

    with pytest.raises(ValueError):
        source.handle({**messages('a'), 'resubmit': {'pipeline': 'renamed'}}, None)


def test_a_fault_becomes_the_resubmission_of_its_records_to_its_rule(monkeypatch):
    monkeypatch.setenv('AWS_LAMBDA_FUNCTION_NAME', 'things-listener')
    record = messages('a')['Records'][0]
    err = RuntimeError('a failed')
    err.uow = {'pipeline': 'second', 'record': record, 'event': {'type': 'thing-created', 'name': 'a'}}
    fault = json.loads(json.dumps(format_fault(err), default=str))   # as it travels on the bus
    assert resubmission(fault) == {
        'Records': [record],
        'resubmit': {'pipeline': 'second', 'fault_id': fault['id'], 'first_fault_id': fault['id'], 'attempt': 2},
    }
    assert resubmission_target(fault) == 'things-listener'

    batch = {**fault, 'uow': {'batch': [{'record': record}, {'record': {**record, 'messageId': 'm2'}}]}}
    assert [r['messageId'] for r in resubmission(batch)['Records']] == [record['messageId'], 'm2']


@pytest.mark.parametrize('fault', [
    {'tags': {'pipeline': 'undefined'}, 'uow': {'record': {'messageId': 'm'}}},
    {'tags': {'pipeline': 'first'}, 'uow': {}},
])
def test_a_fault_without_its_rule_or_its_record_cant_be_resubmitted(fault):
    with pytest.raises(ValueError):
        resubmission(fault)
    with pytest.raises(ValueError):
        resubmission_target(fault)


def test_logging_a_unit_of_work_never_fails_its_pipeline():
    logger = MagicMock()
    logger.debug.side_effect = TypeError("'Projection' object does not support item assignment")
    uow = {'event': {'type': 'thing-created', 'id': 'e1'}}
    print_start(logger)(uow)
    print_end(logger)(uow)
    assert logger.warning.call_count == 2
    logger.warning.side_effect = RuntimeError('logger down')
    print_end(logger)(uow)


def test_a_fault_on_a_batch_sends_back_every_record_of_the_batch():
    source = SqsSource(RulesRegistry(), concurrency=False, report_batch_item_failures=True, retry_faults=True)
    records = messages('a', 'b')['Records']
    result = runner_module.RunResult(faulted=[{'batch': [{'record': record} for record in records]}])
    assert [item['itemIdentifier'][-1] for item in source._failures([], result)] == ['0', '1']


def test_a_resubmission_raises_an_unexpected_error_even_when_reporting():
    source = SqsSource(RulesRegistry().registry(BuggyFlavor()), concurrency=False, report_batch_item_failures=True)
    with pytest.raises(KeyError):
        source.handle({**messages('b'), 'resubmit': {'pipeline': 'buggy', 'fault_id': 'f1'}}, None)


def test_a_resubmission_that_faults_again_names_the_fault_it_retried_and_counts_the_attempts(monkeypatch):
    monkeypatch.setenv('AWS_LAMBDA_FUNCTION_NAME', 'things-listener')
    faults = []
    source = SqsSource(
        RulesRegistry().registry(task('first', failing_on('a'))),
        concurrency=False,
        on_fault=lambda err: faults.append(json.loads(json.dumps(format_fault(err), default=str))),
    )
    source.handle(messages('a'), None)
    first = faults[-1]
    assert 'attempt' not in first['tags']

    source.handle(resubmission(first), None)
    second = faults[-1]
    assert second['tags'] | {'functionname': None} == {
        'functionname': None,
        'pipeline': 'first',
        'resubmitted_from': first['id'],
        'first_fault_id': first['id'],
        'attempt': 2,
    }

    source.handle(resubmission(second), None)
    third = faults[-1]
    assert (third['tags']['resubmitted_from'], third['tags']['first_fault_id'], third['tags']['attempt']) == (second['id'], first['id'], 3)


def test_a_fault_on_a_batch_of_a_resubmission_takes_the_marker_of_its_units():
    from modmex_lambda.stream.utils.faults import _resubmission_tags
    marker = {'pipeline': 'first', 'fault_id': 'f2', 'first_fault_id': 'f1', 'attempt': 3}
    assert _resubmission_tags({'batch': [{'record': {}}, {'resubmit': marker}]}) == {
        'resubmitted_from': 'f2', 'first_fault_id': 'f1', 'attempt': 3,
    }
    assert _resubmission_tags({'resubmit': {'fault_id': 'f1'}}) == {'resubmitted_from': 'f1', 'first_fault_id': 'f1', 'attempt': 2}
    assert _resubmission_tags({'batch': [{'record': {}}]}) == {}


def test_a_failed_record_without_its_identifier_fails_the_whole_invocation():
    source = SourceHandler(
        lambda event: [{'record': record, 'event': {'type': 'thing-created', 'name': 'b'}} for record in event['Records']],
        RulesRegistry().registry(BuggyFlavor()),
        concurrency=False,
        report_batch_item_failures=True,
        item_identifier=lambda record: record.get('id'),
    )
    with pytest.raises(RuntimeError):
        source.handle({'Records': [{'id': '1'}, {}]}, None)


def test_a_decorated_handler_that_doesnt_report_answers_its_own_response():
    @sqs_source(RulesRegistry(), concurrency=False, report_batch_item_failures=False)
    def handler(_event, _context):
        return {'statusCode': 200}

    assert handler(messages('a'), None) == {'statusCode': 200}


def busy_on(name):
    def execute(uow, _task):
        if uow['event']['name'] == name:
            raise RetryLater(f'{name} is busy')
        return 'done'
    return execute


@pytest.mark.parametrize('concurrency', [False, True])
def test_retry_later_sends_its_record_back_with_no_fault_and_no_error(concurrency):
    faults, errors, done = [], [], []
    source = SqsSource(
        RulesRegistry().registry(task('first', busy_on('b'))),
        concurrency=concurrency,
        on_fault=faults.append,
        on_error=lambda pipeline_id, err: errors.append(pipeline_id),
        on_next=lambda pipeline_id, uow: done.append(uow['event']['name']),
    )
    answer = source.handle(messages('a', 'b', 'c'), None)
    assert answer == {'batchItemFailures': [{'itemIdentifier': '00000000-0000-0000-0000-000000000001'}]}
    assert (faults, errors, sorted(done)) == ([], [], ['a', 'c'])


def test_retry_later_comes_back_without_retry_faults_and_once_with_it():
    source = SqsSource(
        RulesRegistry().registry(task('first', busy_on('b')), task('second', failing_on('b'))),
        concurrency=False,
        retry_faults=True,
    )
    answer = source.handle(messages('a', 'b'), None)
    assert answer == {'batchItemFailures': [{'itemIdentifier': '00000000-0000-0000-0000-000000000001'}]}


def test_retry_later_is_a_fault_where_nothing_reads_batch_item_failures_and_nothing_is_raised():
    registry = RulesRegistry().registry(task('first', busy_on('b')), task('second', lambda uow, _task: 'done'))
    faults, done = [], []
    off = SqsSource(registry, concurrency=False, report_batch_item_failures=False, on_fault=faults.append,
                    on_next=lambda pipeline_id, uow: done.append(pipeline_id))
    assert off.handle(messages('a', 'b'), None) == {'statusCode': 200}
    resubmitted = SqsSource(registry, concurrency=False, on_fault=faults.append)
    assert resubmitted.handle({**messages('b'), 'resubmit': {'pipeline': 'first', 'fault_id': 'f1'}}, None) == {'batchItemFailures': []}
    assert [type(err).__name__ for err in faults] == ['RetryLater', 'RetryLater']
    assert sorted(done) == ['first', 'second', 'second']


def test_retry_later_in_a_run_without_a_source_is_a_fault_and_the_stream_goes_on():
    faults, done = [], []
    result = runner_module.run(
        from_sqs(messages('a', 'b', 'c')),
        RulesRegistry().registry(task('first', busy_on('b'))),
        concurrency=False,
        on_fault=faults.append,
        on_next=lambda pipeline_id, uow: done.append(uow['event']['name']),
    )
    assert (result.retried, len(result.faulted), done) == ([], 1, ['a', 'c'])


def test_retry_later_is_exported_from_the_stream_package():
    from modmex_lambda.stream import RetryLater as exported
    assert exported is RetryLater


QUEUE_ARN = 'arn:aws:sqs:us-east-1:123456789012:the-queue'


def queued(*names, attributes=None):
    event = messages(*names)
    for record in event['Records']:
        record['eventSourceARN'] = QUEUE_ARN
        if attributes is not None:
            record['messageAttributes'] = attributes
    return event


def test_with_requeue_retry_later_sends_a_delayed_copy_and_counts_the_record_as_processed():
    client = MagicMock()
    source = SqsSource(
        RulesRegistry().registry(task('first', busy_on('b'))),
        concurrency=False,
        retry_later_requeue=True,
        retry_later_delay=(5, 9),
        sqs_client=client,
    )
    answer = source.handle(queued('a', 'b', 'c', attributes={'kind': {'dataType': 'String', 'stringValue': 'x'}}), None)
    assert answer == {'batchItemFailures': []}
    client.send_message.assert_called_once()
    sent = client.send_message.call_args.kwargs
    assert sent['QueueUrl'] == 'https://sqs.us-east-1.amazonaws.com/123456789012/the-queue'
    assert json.loads(sent['MessageBody'])['name'] == 'b'
    assert 5 <= sent['DelaySeconds'] <= 9
    assert sent['MessageAttributes'] == {
        'kind': {'DataType': 'String', 'StringValue': 'x'},
        'modmex-retry-later': {'DataType': 'Number', 'StringValue': '1'},
    }


def test_a_requeued_copy_counts_its_requeues_and_comes_back_as_a_failure_past_the_limit():
    client = MagicMock()
    source = SqsSource(
        RulesRegistry().registry(task('first', busy_on('b'))),
        concurrency=False,
        retry_later_requeue=True,
        retry_later_limit=3,
        sqs_client=client,
    )
    second = source.handle(queued('b', attributes={'modmex-retry-later': {'dataType': 'Number', 'stringValue': '2'}}), None)
    assert second == {'batchItemFailures': []}
    assert client.send_message.call_args.kwargs['MessageAttributes']['modmex-retry-later']['StringValue'] == '3'
    client.reset_mock()
    last = source.handle(queued('b', attributes={'modmex-retry-later': {'dataType': 'Number', 'stringValue': '3'}}), None)
    assert last == {'batchItemFailures': [{'itemIdentifier': '00000000-0000-0000-0000-000000000000'}]}
    client.send_message.assert_not_called()


def test_a_copy_that_cant_be_sent_goes_back_as_a_failure():
    client = MagicMock()
    client.send_message.side_effect = RuntimeError('throttled')
    source = SqsSource(
        RulesRegistry().registry(task('first', busy_on('b'))),
        concurrency=False,
        retry_later_requeue=True,
        sqs_client=client,
    )
    answer = source.handle(queued('a', 'b'), None)
    assert answer == {'batchItemFailures': [{'itemIdentifier': '00000000-0000-0000-0000-000000000001'}]}


def test_a_record_that_comes_back_for_a_fault_too_is_not_also_requeued():
    client = MagicMock()
    source = SqsSource(
        RulesRegistry().registry(task('first', busy_on('b')), task('second', failing_on('b'))),
        concurrency=False,
        retry_faults=True,
        retry_later_requeue=True,
        sqs_client=client,
    )
    answer = source.handle(queued('a', 'b'), None)
    assert answer == {'batchItemFailures': [{'itemIdentifier': '00000000-0000-0000-0000-000000000001'}]}
    client.send_message.assert_not_called()


def test_without_requeue_retry_later_still_goes_back_as_a_failure():
    client = MagicMock()
    source = SqsSource(RulesRegistry().registry(task('first', busy_on('b'))), concurrency=False, sqs_client=client)
    answer = source.handle(queued('b'), None)
    assert answer == {'batchItemFailures': [{'itemIdentifier': '00000000-0000-0000-0000-000000000000'}]}
    client.send_message.assert_not_called()
