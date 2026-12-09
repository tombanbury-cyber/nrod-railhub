"""On-demand Realtime Trains location lookups."""

import os
from typing import Any, Dict

import requests


class RTTError(Exception):
    """A lookup could not be completed."""


def lookup_location(code: str, time_from: str, window: int, config_token: object = None) -> Dict[str, Any]:
    token = os.environ.get("NROD_RAILHUB_RTT_TOKEN", "").strip()
    if not token and config_token is not None:
        if not isinstance(config_token, str):
            raise RTTError("The rtt_token configuration value must be a string.")
        token = config_token.strip()
    if not token:
        raise RTTError("Set rtt_token in the YAML configuration or NROD_RAILHUB_RTT_TOKEN in the environment.")

    params = {"code": code, "timeWindow": window}
    if time_from:
        params["timeFrom"] = time_from
    try:
        response = requests.get(
            "https://data.rtt.io/gb-nr/location",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise RTTError("Could not connect to Realtime Trains. Please try again.") from None

    if response.status_code == 204:
        return {"services": []}
    if response.status_code == 429:
        raise RTTError("Realtime Trains rate limit reached. Please try again later.")
    if response.status_code in (401, 403):
        raise RTTError("Realtime Trains rejected the token or its entitlements.")
    if response.status_code != 200:
        raise RTTError(f"Realtime Trains returned HTTP {response.status_code}.")
    try:
        payload = response.json()
    except ValueError:
        raise RTTError("Realtime Trains returned an invalid response.") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("services"), list):
        raise RTTError("Realtime Trains returned an invalid response.")
    for service in payload["services"]:
        if not isinstance(service, dict):
            raise RTTError("Realtime Trains returned an invalid service.")
        for field in ("scheduleMetadata", "temporalData"):
            if service.get(field) is not None and not isinstance(service[field], dict):
                raise RTTError("Realtime Trains returned an invalid service.")
    return payload
