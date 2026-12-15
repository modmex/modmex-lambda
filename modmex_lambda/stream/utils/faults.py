import os
import traceback
from uuid import uuid1, uuid4
from typing import Any, Callable
from contextvars import ContextVar
from reactivex import operators as ops, create, Observer
from  pydash import map_, clone_deep_with, pick
from .time import now
from ..retry_later import RetryLater


FAULT_EVENT_TYPE = 'fault'

the_faults = []

FaultHandler = Callable[[Any], None]

active_fault_handler: ContextVar[FaultHandler | None] = ContextVar(
    "reactive_fault_handler",
    default=None,
)

RetryHandler = Callable[[Any], None]

active_retry_handler: ContextVar[RetryHandler | None] = ContextVar(
    "reactive_retry_handler",
    default=None,
)



def throw_fault(uow, ignore=False):
    def wrapper(err):
        if not ignore:
            # adorn the troubled uow
            # for processing in the errors handler
            err.uow = uow
        raise err
    return wrapper


def faulty(funct, ignore=False):
    #pylint: disable=inconsistent-return-statements
    def wrapper(uow, **kwargs):
        try:
            return funct(uow, **kwargs)
        except Exception as e: #pylint: disable=broad-except
            #print("add exception to list")
            throw_fault(uow, ignore)(e)
    return wrapper


def format_fault(err: Exception):
    return {
        'id': str(uuid1()),
        'partition_key': str(uuid4()),
        'type': FAULT_EVENT_TYPE,
        'timestamp': now(),
        'tags':{
            'functionname': os.getenv('AWS_LAMBDA_FUNCTION_NAME'),
            'pipeline': err.uow.get('pipeline') or 'undefined',
            **_resubmission_tags(err.uow),
        },
        'err': {
            'name': type(err).__name__,
            'message': str(err),
            'stack': traceback.format_exc()
        },
        'uow': _trim_and_redact(err.uow)
    }

def _resubmission_tags(uow) -> dict:
    """A fault of a resubmission names the fault it retried, the first fault of the chain and the attempt (the first fault is 1)."""
    units = uow.get('batch') or [uow]
    marker = next((unit.get('resubmit') for unit in units if isinstance(unit, dict) and unit.get('resubmit')), None)
    if not marker:
        return {}
    return {
        'resubmitted_from': marker.get('fault_id'),
        'first_fault_id': marker.get('first_fault_id') or marker.get('fault_id'),
        'attempt': marker.get('attempt') or 2,
    }

def flush_faults(rule):
    rule['logger'].info("flush faults")
    rule['logger'].info(the_faults)
    def push_errors(observer: Observer, _):
        while len(the_faults) > 0:
            observer.on_next(the_faults.pop(0))
        observer.on_completed()
    create(push_errors).pipe(
        ops.map(lambda fault: {'event': fault}),
        rule['publish'](pick(rule,[
            'logger',
            'bus_name'
        ])),
    ).subscribe()


def _trim_and_redact(_uow):
    # pylint: disable=unused-argument,inconsistent-return-statements
    def clone_customizer(value, key, obj):
        if not callable(value):
            return value
    def tr(uow):
        return {
            'pipeline': uow.get('pipeline'),
            'record': uow.get('record'),
            **clone_deep_with(
                {
                    'event': uow.get('event')
                },
                clone_customizer
            )
        }
    if not 'batch' in _uow:
        return tr(_uow)
    return {
        'batch': map_(
            _uow.get('batch', []),
            lambda u: tr(u) # pylint: disable=unnecessary-lambda
        )
    }


def faults(err):
    if isinstance(err, RetryLater) and hasattr(err, 'uow'):
        retry_handler = active_retry_handler.get()
        if retry_handler:
            retry_handler(err)
            return
        # Nothing can give the record back here: it becomes a fault like any handled failure, never an error that
        # stops the stream.
    if hasattr(err, 'uow'):
        fault_handler = active_fault_handler.get()
        if fault_handler:
            fault_handler(err)
        the_faults.append(format_fault(err))
    else:
        # raise unhandled/unexpected exceptions to stop processing
        raise err
