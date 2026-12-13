import json
from pydash import get
from modmex_lambda.stream.utils.uow import trim_and_redact


def print_start(logger):
    def wrapper(uow):
        try:
            logger.debug(
                'start type: %s, eid: %s',
                get(uow, 'event.type'),
                get(uow, 'event.id'),
            )
        except Exception as err:  # pylint: disable=broad-except
            _not_logged(logger, uow, err)
    return wrapper


def print_end(logger):
    def wrapper(uow):
        try:
            logger.debug(
                'end type: %s, eid: %s, uow: %s',
                get(uow, 'event.type'),
                get(uow, 'event.id'),
                json.dumps(trim_and_redact(uow), default=str),
            )
        except Exception as err:  # pylint: disable=broad-except
            _not_logged(logger, uow, err)
    return wrapper


def _not_logged(logger, uow, err):
    """Logging a unit of work never fails its pipeline: the work is already done, and failing here makes the source retry it."""
    try:
        logger.warning(
            'uow not logged, type: %s, eid: %s, error: %r',
            get(uow, 'event.type'),
            get(uow, 'event.id'),
            err,
        )
    except Exception:  # pylint: disable=broad-except
        pass
