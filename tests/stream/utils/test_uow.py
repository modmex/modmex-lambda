from array import array
from expects import equal, expect
from modmex_lambda.stream.utils.uow import trim_and_redact


def test_trim_and_redact_uow():
    uow = {
        'pipeline': 'test',
        'record': {
            'secret': 'do-not-redact-record',
        },
        'event': {
            'eem': {
                'fields': ['secret'],
            },
            'secret': 'redact-me',
            'visible': 'keep-me',
        },
        'secret': 'redact-me-too',
        'decryptResponse': {
            'ignore': True,
        },
        'payload': b'abcdef',
        'typed': memoryview(b'abcd'),
    }

    result = trim_and_redact(uow)

    expect(result).to(equal({
        'pipeline': 'test',
        'record': {
            'secret': 'do-not-redact-record',
        },
        'event': {
            'eem': {
                'fields': ['secret'],
            },
            'secret': '[REDACTED]',
            'visible': 'keep-me',
        },
        'secret': '[REDACTED]',
        'payload': '[BUFFER: 6]',
        'typed': '[TYPED_ARRAY: 4]',
    }))


def test_trim_and_redact_prefers_undecrypted_event():
    uow = {
        'pipeline': 'test',
        'record': {},
        'event': {
            'secret': 'encrypted',
        },
        'undecryptedEvent': {
            'eem': {
                'fields': ['secret'],
            },
            'secret': 'plain',
        },
    }

    result = trim_and_redact(uow)

    expect(result['event']).to(equal({
        'eem': {
            'fields': ['secret'],
        },
        'secret': '[REDACTED]',
    }))


def test_trim_and_redact_batch_and_circular_references():
    circular = {
        'value': 'root',
    }
    circular['self'] = circular

    result = trim_and_redact({
        'batch': [
            {
                'pipeline': 'test1',
                'record': {},
                'event': {
                    'eem': {
                        'fields': ['token'],
                    },
                    'token': 'redact-me',
                    'typed': array('I', [1, 2]),
                },
            },
            {
                'pipeline': 'test2',
                'record': {},
                'event': {
                    'token': 'redact-me-too',
                    'nested': circular,
                },
            },
        ],
        'metadata': {
            'token': 'redact-me-three',
        },
    })

    expect(result['batch'][0]['event']['token']).to(equal('[REDACTED]'))
    expect(result['batch'][0]['event']['typed']).to(equal('[TYPED_ARRAY: 8]'))
    expect(result['batch'][1]['event']['token']).to(equal('[REDACTED]'))
    expect(result['batch'][1]['event']['nested']['self']).to(equal('[CIRCULAR]'))
    expect(result['metadata']['token']).to(equal('[REDACTED]'))


def test_trim_and_redact_circular_list_tuple_and_set():
    circular_list = ['root']
    circular_list.append(circular_list)
    circular_tuple = (circular_list,)

    result = trim_and_redact({
        'pipeline': 'test',
        'record': {},
        'event': {
            'items': circular_list,
            'tuple': circular_tuple,
            'set': {'token'},
        },
    })

    expect(result['event']['items'][1]).to(equal('[CIRCULAR]'))
    expect(result['event']['tuple'][0]).to(equal('[CIRCULAR]'))
    expect(result['event']['set']).to(equal({'token'}))


def test_trim_and_redact_logs_models_and_dataclasses_a_step_returned():
    import dataclasses
    from datetime import datetime, timezone
    from enum import Enum

    from modmex import BaseModel

    class Status(Enum):
        ABANDONED = 'abandoned'

    class Run(BaseModel):
        id: str
        status: Status
        token: str
        at: datetime

    @dataclasses.dataclass
    class Sent:
        provider_id: str
        token: str

    uow = {
        'event': {'eem': {'fields': ['token']}},
        'result': Run(id='r1', status=Status.ABANDONED, token='secret', at=datetime(2026, 12, 5, tzinfo=timezone.utc)),
        'sent': Sent(provider_id='SM1', token='secret'),
    }

    trimmed = trim_and_redact(uow)

    result = trimmed['result']
    assert (result['id'], getattr(result['status'], 'value', result['status']), result['token']) == ('r1', 'abandoned', '[REDACTED]')
    assert str(result['at']).startswith('2026-12-05')
    assert trimmed['sent'] == {'provider_id': 'SM1', 'token': '[REDACTED]'}


def test_trim_and_redact_leaves_a_mock_alone():
    from unittest.mock import MagicMock

    trimmed = trim_and_redact({'event': {}, 'result': MagicMock()})

    assert 'result' in trimmed
