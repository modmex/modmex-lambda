"""Resubmitting a fault to the rule that failed it.

A fault event (``faults.format_fault``) keeps the function, the pipeline (rule id) and the unit of work with its source
record. ``resubmission(fault)`` builds the payload to invoke that function with directly: the original records plus
``{"resubmit": {"pipeline": ...}}``, so the source runs only that rule and the rules that already succeeded on the record
don't run again::

    fault = event["detail"]                      # a fault event from the bus
    answer = lambda_client.invoke(
        FunctionName=resubmission_target(fault),
        InvocationType="RequestResponse",      # the caller hears at once whether it worked
        Payload=json.dumps(resubmission(fault)),
    )
    failed_again = "FunctionError" in answer

A resubmission never reports batch item failures: an unexpected error fails the invocation, so the caller sees it. A
handled fault publishes a new fault for the same rule whose tags name the fault it retried (``resubmitted_from``), the
first fault of the chain (``first_fault_id``) and the attempt (the first fault is 1): a monitor can stop retrying after N.
"""
from typing import Any

RESUBMIT_KEY = 'resubmit'


def resubmission(fault: dict[str, Any]) -> dict[str, Any]:
    tags = fault.get('tags') or {}
    pipeline = tags.get('pipeline')
    if not pipeline or pipeline == 'undefined':
        raise ValueError("The fault doesn't say which pipeline failed: it can't be resubmitted to one rule")
    uow = fault.get('uow') or {}
    units = uow['batch'] if 'batch' in uow else [uow]
    records = [unit.get('record') for unit in units if unit.get('record')]
    if not records:
        raise ValueError("The fault has no source record to resubmit")
    return {
        'Records': records,
        RESUBMIT_KEY: {
            'pipeline': pipeline,
            'fault_id': fault.get('id'),
            'first_fault_id': tags.get('first_fault_id') or fault.get('id'),
            'attempt': int(tags.get('attempt') or 1) + 1,
        },
    }


def resubmission_target(fault: dict[str, Any]) -> str:
    function_name = (fault.get('tags') or {}).get('functionname')
    if not function_name:
        raise ValueError("The fault doesn't say which function failed")
    return function_name
