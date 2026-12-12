"""Application-local AI preferences and origin-scoped in-memory credentials."""

from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock, RLock
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, StringConstraints, ValidationError, model_validator

from .campaign_store import StaleRevision
from .live_provider import ProviderConfig, ProviderError
from .openrouter import OPENROUTER_URL, model_parts, valid_route
from .world import WorldRecord


class AISettings(WorldRecord):
    service: Literal["scripted", "openrouter", "custom"] = "scripted"
    base_url: Annotated[str, StringConstraints(max_length=512)] = ""
    model: Annotated[str, StringConstraints(max_length=120)] = ""
    route: Annotated[str, StringConstraints(max_length=160)] = ""
    allow_fallbacks: bool | None = None
    timeout: Annotated[float, Field(ge=1, le=90)] = 20
    output_tokens: Annotated[int, Field(ge=128, le=8000)] = 2400
    context_chars: Annotated[int, Field(ge=8000, le=160000)] = 50000
    response_format: Literal["json_object", "json_schema", "none"] = "json_object"

    @model_validator(mode="after")
    def check_service(self) -> "AISettings":
        for value in (self.base_url, self.model, self.route):
            if value != value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise ValueError("Setting contains invalid whitespace")
        if self.service != "openrouter" and (self.route or self.allow_fallbacks is not None):
            raise ValueError("Routing is available only for OpenRouter")
        if self.service in {"scripted", "openrouter"} and self.base_url:
            raise ValueError("Only the custom service accepts a URL")
        if self.service == "openrouter" and (
            (self.model and not model_parts(self.model)) or (self.route and not valid_route(self.route))
            or (self.route and not self.model)
        ):
            raise ValueError("Enter a valid OpenRouter model and routing tag")
        if self.service == "custom" and self.base_url:
            # Validate the origin even when the user is still choosing a model.
            self.to_provider("", fallback_model="configuration-check")
        return self

    def to_provider(self, credential: str, *, fallback_model: str = "") -> ProviderConfig:
        return ProviderConfig(
            base_url=OPENROUTER_URL if self.service == "openrouter" else self.base_url,
            model=self.model or fallback_model,
            credential=credential, timeout=self.timeout, output_tokens=self.output_tokens,
            context_chars=self.context_chars, response_format=self.response_format,
            service="openrouter" if self.service == "openrouter" else "custom",
            route=self.route, allow_fallbacks=self.allow_fallbacks,
        )

    @property
    def scope(self) -> tuple | None:
        if self.service == "scripted":
            return None
        if self.service == "openrouter":
            return ("openrouter", "https", "openrouter.ai", 443)
        if not self.base_url:
            return None
        parsed = urlsplit(self.base_url)
        return ("custom", parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))


class SavedSettings(WorldRecord):
    revision: Annotated[int, Field(ge=0)] = 0
    settings: AISettings | None = None


class UpdateSettings(WorldRecord):
    revision: Annotated[int, Field(ge=0)]
    settings: AISettings
    key_action: Literal["keep", "replace", "clear"] = "keep"
    key: SecretStr | None = None
    confirm_origin_change: bool = False
    confirm_route_for_model: bool = False


class SettingsRevision(WorldRecord):
    revision: Annotated[int, Field(ge=0)]


@dataclass(frozen=True, slots=True)
class ActiveSettings:
    revision: int
    settings: AISettings
    source: str
    credential_status: str
    config: ProviderConfig | None = None
    error: str | None = None

    def public(self) -> dict:
        return {
            "revision": self.revision, "settings": self.settings.model_dump(), "source": self.source,
            "credential_status": self.credential_status, "ready": not self.error, "error": self.error,
        }


def _seed():
    mode = os.environ.get("STARFORGED_AI_MODE", "scripted")
    if mode == "scripted":
        return AISettings()
    if mode != "live":
        raise ProviderError("Set the server mode to scripted or live")
    url = os.environ.get("STARFORGED_AI_BASE_URL", "")
    try:
        settings = AISettings(
            service="openrouter" if url.rstrip("/") == OPENROUTER_URL else "custom",
            base_url="" if url.rstrip("/") == OPENROUTER_URL else url,
            model=os.environ.get("STARFORGED_AI_MODEL", ""),
            response_format=os.environ.get("STARFORGED_AI_RESPONSE_FORMAT", "json_object"),
            timeout=float(os.environ.get("STARFORGED_AI_TIMEOUT", "20")),
            output_tokens=int(os.environ.get("STARFORGED_AI_OUTPUT_TOKENS", "2400")),
            context_chars=int(os.environ.get("STARFORGED_AI_CONTEXT_CHARS", "50000")),
        )
        return settings
    except (ValidationError, ValueError):
        raise ProviderError("Environment AI configuration is invalid") from None


def _environment_credential():
    # An explicit configured origin scopes the key even if startup mode is offline.
    url = os.environ.get("STARFORGED_AI_BASE_URL", "")
    token = os.environ.get("STARFORGED_AI_TOKEN", "")
    if not url or not token:
        return None, ""
    try:
        _validate_key(token)
        if token in url or token in os.environ.get("STARFORGED_AI_MODEL", ""):
            raise ProviderError("Environment configuration includes a key in a non-secret field")
        if url.rstrip("/") == OPENROUTER_URL:
            return AISettings(service="openrouter").scope, token
        return AISettings(service="custom", base_url=url).scope, token
    except (ValidationError, ValueError):
        raise ProviderError("Environment credential configuration is invalid") from None


def _validate_key(key: str):
    if not 1 <= len(key) <= 4096 or any(not 33 <= ord(char) <= 126 for char in key):
        raise ProviderError("Enter a non-empty API key without whitespace")


class SettingsStore:
    def __init__(self, path: Path):
        self.path = path
        self._lock = RLock()
        self._runtime_key: tuple[tuple, str] | None = None

    def _load(self) -> SavedSettings:
        try:
            with self.path.open("rb") as source:
                data = source.read(16385)
        except FileNotFoundError:
            return SavedSettings()
        except OSError:
            raise ProviderError("Could not read local AI settings") from None
        try:
            if len(data) > 16384:
                raise ValueError
            return SavedSettings.model_validate_json(data)
        except ValueError:
            raise ProviderError("Local AI settings are invalid; use Reset to restore the environment defaults") from None

    def _save(self, settings: SavedSettings):
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.path.parent, delete=False) as target:
                temporary = Path(target.name)
                target.write(settings.model_dump_json().encode())
                target.flush()
                os.fsync(target.fileno())
            temporary.replace(self.path)
        except OSError:
            raise ProviderError("Could not save local AI settings") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _credential(self, scope, env_scope, env_key):
        if scope is not None:
            if self._runtime_key and self._runtime_key[0] == scope:
                return self._runtime_key[1], "runtime" if self._runtime_key[1] else "missing"
            if scope == env_scope and env_key:
                return env_key, "environment"
        return "", "missing"

    def catalogue_key(self) -> str:
        with self._lock:
            try:
                env_scope, env_key = _environment_credential()
            except ProviderError:
                env_scope, env_key = None, ""
            return self._credential(AISettings(service="openrouter").scope, env_scope, env_key)[0]

    def active(self) -> ActiveSettings:
        with self._lock:
            try:
                saved = self._load()
            except ProviderError as exc:
                return ActiveSettings(0, AISettings(), "invalid", "missing", error=str(exc))
            try:
                seed = _seed()
                seed_error = None
            except ProviderError as exc:
                seed, seed_error = AISettings(), str(exc)
            try:
                env_scope, env_key = _environment_credential()
            except ProviderError as exc:
                env_scope, env_key = None, ""
                if saved.settings is None and seed.service != "scripted":
                    seed_error = str(exc)
                    seed = AISettings(service=seed.service)
            settings = saved.settings or seed
            source = "saved" if saved.settings else "environment" if os.environ.get("STARFORGED_AI_MODE") else "default"
            key, status = self._credential(settings.scope, env_scope, env_key)
            error = seed_error if saved.settings is None else None
            config = None
            if settings.service != "scripted" and not error:
                try:
                    if settings.service == "openrouter" and not key:
                        raise ProviderError("Enter and save an OpenRouter API key")
                    config = settings.to_provider(key)
                except ProviderError as exc:
                    error = str(exc)
            return ActiveSettings(saved.revision, settings, source, status, config, error)

    def update(self, update: UpdateSettings) -> ActiveSettings:
        with self._lock:
            old = self.active()
            if old.source == "invalid":
                raise ProviderError(old.error)
            if old.revision != update.revision:
                raise StaleRevision("AI settings changed. Reload them before saving")
            new = update.settings
            if (new.service == "custom" and old.settings.scope and new.scope
                and old.settings.scope != new.scope and not update.confirm_origin_change):
                raise ProviderError("Confirm the new custom origin before saving")
            if (new.service == old.settings.service == "openrouter" and old.settings.model != new.model
                and (old.settings.route or new.route) and not update.confirm_route_for_model):
                raise ProviderError("Confirm the specific routing tag for the changed model")
            if (update.key is not None) != (update.key_action == "replace"):
                raise ProviderError("Provide a key only when replacing credentials")
            key = update.key.get_secret_value() if update.key else ""
            if update.key_action == "replace":
                if new.scope is None:
                    raise ProviderError("Choose a live service and endpoint before assigning a key")
                _validate_key(key)
            values = (new.base_url, new.model, new.route)
            secrets = (key, os.environ.get("STARFORGED_AI_TOKEN", ""), self._runtime_key[1] if self._runtime_key else "")
            if any(secret and secret in value for secret in secrets for value in values):
                raise ProviderError("Use the API key field for credential text")
            self._save(SavedSettings(revision=old.revision + 1, settings=new))
            if old.settings.scope != new.scope:
                self._runtime_key = None
            if update.key_action != "keep" and new.scope is not None:
                self._runtime_key = (new.scope, key)
            return self.active()

    def reset(self, revision: int) -> ActiveSettings:
        with self._lock:
            old = self.active()
            if old.revision != revision:
                raise StaleRevision("AI settings changed. Reload them before resetting")
            self._save(SavedSettings(revision=revision + 1))
            self._runtime_key = None
            return self.active()


_STORES_LOCK = Lock()


@lru_cache(maxsize=None)
def _store_at(path: Path) -> SettingsStore:
    return SettingsStore(path)


def settings_store() -> SettingsStore:
    path = Path(os.environ.get("STARFORGED_AI_SETTINGS_FILE", "settings/ai.json")).resolve()
    with _STORES_LOCK:
        return _store_at(path)
