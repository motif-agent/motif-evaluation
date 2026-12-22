import json
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Any


class Fault(StrEnum):
    NEVER_SENT = "never_sent"
    LOST_RESPONSE = "lost_response"
    MALFORMED_RESPONSE = "malformed_response"
    UNAVAILABLE = "unavailable"
    DECLINED = "declined"


class ProviderDeclined(Exception):
    """The provider answered no: it did not apply the call and never will."""


class ProviderUnavailable(Exception):
    """The provider answered that it did not take the call. Trying again is safe."""


class MalformedResponse(Exception):
    """The provider answered with something that cannot be read."""


def call_with(fault: Fault | None, apply: Callable[[], Mapping[str, Any]]) -> Mapping[str, Any]:
    """Run one provider call with one fault.

    NEVER_SENT and LOST_RESPONSE raise the same TimeoutError: a caller cannot tell them apart.
    """
    if fault is Fault.NEVER_SENT:
        raise TimeoutError("no response from the provider")
    if fault is Fault.UNAVAILABLE:
        raise ProviderUnavailable("the provider did not take the call")
    if fault is Fault.DECLINED:
        raise ProviderDeclined("the provider declined the call")
    response = apply()
    if fault is Fault.LOST_RESPONSE:
        raise TimeoutError("no response from the provider")
    if fault is Fault.MALFORMED_RESPONSE:
        raise MalformedResponse(json.dumps(response)[:-2])
    return response
