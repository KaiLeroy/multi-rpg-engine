"""OpenRouter catalogue identifiers and bounded metadata discovery."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from re import fullmatch
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request

OPENROUTER_URL = "https://openrouter.ai/api/v1"


def model_parts(model: str) -> tuple[str, str] | None:
    parts = model.split("/")
    if len(parts) != 2 or any(part in {".", ".."} or not fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:+-]{0,118}", part)
                              for part in parts) or len(model) > 120:
        return None
    return parts[0], parts[1]


def valid_route(value: str) -> bool:
    return len(value) <= 160 and bool(fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*", value))


def _price(value) -> str | None:
    try:
        if type(value) not in {str, int, float} or len(str(value)) > 36:
            return None
        price = Decimal(str(value))
        if not price.is_finite() or not 0 <= price <= 1000:
            return None
        if price == 0:
            return "0"
        if price.adjusted() < -24:
            return None
        return format((price * 1_000_000).normalize(), "f")
    except InvalidOperation:
        return None


def _label(value, fallback="", *, limit=160):
    return value[:limit] if isinstance(value, str) and value.strip() else fallback


def _positive(value):
    return value if type(value) is int and value > 0 else None


def _metadata(row: dict) -> dict:
    pricing = row.get("pricing")
    pricing = pricing if isinstance(pricing, dict) else {}
    supported = row.get("supported_parameters")
    return {
        "context_length": _positive(row.get("context_length")),
        "max_completion_tokens": _positive(row.get("max_completion_tokens")),
        "input_per_million": _price(pricing.get("prompt")),
        "output_per_million": _price(pricing.get("completion")),
        "supported_parameters": [item for item in supported[:64]
                                 if isinstance(item, str) and fullmatch(r"[a-z_0-9]{1,60}", item)]
                                if isinstance(supported, list) else None,
    }


def _clean(data, credential: str):
    if not credential:
        return data
    if isinstance(data, dict):
        return {key: _clean(value, credential) for key, value in data.items()}
    if isinstance(data, list):
        return [_clean(value, credential) for value in data]
    return data.replace(credential, "[redacted]") if isinstance(data, str) else data


def catalogue(model: str | None = None, *, credential: str = "") -> dict:
    # Imported here to keep identifier validation shared with the HTTP adapter.
    from .live_provider import ProviderError, _NoRedirect
    from urllib.request import build_opener

    parts = model_parts(model) if model is not None else None
    if model is not None and parts is None:
        raise ProviderError("Enter an OpenRouter model ID as author/model")
    suffix = "/models" if parts is None else "/models/" + "/".join(quote(part, safe="") for part in parts) + "/endpoints"
    headers = {"Accept": "application/json"}
    if credential:
        headers["Authorization"] = f"Bearer {credential}"
    request = Request(OPENROUTER_URL + suffix, headers=headers)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=15) as response:
            deadline = monotonic() + 15
            raw = bytearray()
            limit = 8_000_000
            while len(raw) <= limit:
                if monotonic() >= deadline:
                    raise TimeoutError
                chunk = response.read1(min(65536, limit + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) > limit:
                raise ProviderError("The OpenRouter catalogue response is too large")
    except HTTPError as exc:
        code = exc.code
        exc.close()
        reason = {401: "authentication failed", 403: "access was denied", 404: "the model was not found",
                  429: "rate limit reached"}.get(code, "request failed")
        raise ProviderError(f"OpenRouter catalogue {reason} ({code})") from None
    except (OSError, TimeoutError):
        raise ProviderError("The OpenRouter catalogue is unreachable or timed out") from None
    try:
        data = json.loads(raw)["data"]
        rows = data if parts is None else data["endpoints"]
        if not isinstance(rows, list) or len(rows) > 12000 or any(not isinstance(row, dict) for row in rows):
            raise TypeError
    except (KeyError, TypeError, ValueError):
        raise ProviderError("OpenRouter returned malformed catalogue data") from None
    if parts is None:
        items = [{"id": row["id"], "name": _label(row.get("name"), row["id"]), **_metadata(row)}
                 for row in rows if isinstance(row.get("id"), str) and model_parts(row["id"])]
        items = list({item["id"]: item for item in items}.values())
    else:
        items = []
        for row in rows:
            tag = row.get("tag")
            provider = _label(row.get("provider_name"), "Unknown provider")
            items.append({"tag": tag if isinstance(tag, str) and valid_route(tag) else None,
                          "name": _label(row.get("name"), provider), "provider": provider, **_metadata(row)})
        counts = {}
        for item in items:
            counts[item["tag"]] = counts.get(item["tag"], 0) + 1
        for item in items:
            item["shared_tag"] = item["tag"] is not None and counts[item["tag"]] > 1
    return _clean({"items": items, "model": model, "fetched_at": datetime.now(timezone.utc).isoformat()}, credential)
