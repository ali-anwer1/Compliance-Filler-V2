"""User settings loader and starter ``settings.toml`` generator.

# ported from legacy config.example.toml / common.py config handling

Settings live in ``settings.toml`` inside the external data folder (never in the
code repository). Category definitions, template paths, and storage folder
overrides from v1 are no longer in TOML because SQLite and ``DataPaths`` own them.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from compliance_agent.paths import atomic_write_text
from compliance_agent.ui import UserError

VALID_PROVIDERS = frozenset({"openai", "ollama", "mock"})

DEFAULT_SETTINGS_TOML = """\
# Compliance Agent v2 settings.
# Stored in your data folder (never committed to git).
# API keys are NEVER stored here – use Windows Credential Manager (Settings -> Set API key)
# or the environment variable named in [profiles.openai].api_key_env.

default_profile = "openai"

[client]
# Client documents go to a cloud profile only when cloud_ok = true.
# true confirms client PDFs are redacted before any cloud AI sees them.
cloud_ok = true

[verify]
# --verify: a second small model call checking unflagged rows against their quote/wording.
always = false
profile = ""

[redact]
# Names and short forms always removed when redacting client PDFs (any case).
# Example: names = ["Example Client", "EC"]
names = []
keep = []
drop_images = true
# Must point to a local profile (unredacted client documents never go to the cloud).
llm_profile = "local"

# ---------------------------------------------------------------- local (Ollama)
[profiles.local]
provider = "ollama"
model = "qwen3.5:4b"
host = "http://localhost:11434"
num_ctx = 16384
temperature = 0.0
think = false
timeout_s = 1800
pdf_mode = "text"
compact = true

# ---------------------------------------------------------------- cloud (OpenAI)
[profiles.openai]
provider = "openai"
model = "gpt-6-luna"
api_key_env = "OPENAI_API_KEY"
pdf_mode = "file"
web_search_tool = "web_search"
timeout_s = 600
max_file_mb = 20
compact = false
price_input_per_m = 0.10
price_cached_per_m = 0.01
price_output_per_m = 0.50
price_web_per_call = 0.01

# ---------------------------------------------------------------- test double (no LLM)
[profiles.mock]
provider = "mock"
pdf_mode = "text"
compact = false
"""


@dataclass(frozen=True)
class ClientConfig:
    cloud_ok: bool = True


@dataclass(frozen=True)
class VerifyConfig:
    always: bool = False
    profile: str = ""


@dataclass(frozen=True)
class RedactConfig:
    names: tuple[str, ...] = ()
    keep: tuple[str, ...] = ()
    drop_images: bool = True
    llm_profile: str = "local"


@dataclass(frozen=True)
class ProfileConfig:
    name: str
    provider: str
    model: str = ""
    host: str = ""
    api_key_env: str = ""
    pdf_mode: str = "text"
    web_search_tool: str = "web_search"
    num_ctx: int = 16384
    temperature: float = 0.0
    think: bool = False
    timeout_s: int = 600
    max_file_mb: int = 20
    compact: bool = False
    mock_dir: str = ""
    price_input_per_m: float = 0.0
    price_cached_per_m: float = 0.0
    price_output_per_m: float = 0.0
    price_web_per_call: float = 0.0


@dataclass(frozen=True)
class Settings:
    default_profile: str
    client: ClientConfig = field(default_factory=ClientConfig)
    verify: VerifyConfig = field(default_factory=VerifyConfig)
    redact: RedactConfig = field(default_factory=RedactConfig)
    profiles: dict[str, ProfileConfig] = field(default_factory=dict)

    def get_profile(self, name: str | None = None) -> ProfileConfig:
        """Return the named profile (or ``default_profile``), raising ``UserError`` if unknown."""
        chosen = (name or self.default_profile).strip()
        if chosen not in self.profiles:
            available = ", ".join(sorted(self.profiles)) or "(none)"
            raise UserError(
                f"Unknown AI profile '{chosen}'. Available profiles in settings.toml: {available}."
            )
        return self.profiles[chosen]


def write_default_settings(path: Path, *, overwrite: bool = False) -> bool:
    """Create a starter ``settings.toml`` if missing (or if ``overwrite=True``).

    Returns True when a file was written, False when an existing file was kept.
    """
    if path.exists() and not overwrite:
        return False
    try:
        atomic_write_text(path, DEFAULT_SETTINGS_TOML)
    except OSError as exc:
        raise UserError(f"Could not write settings file at {path}: {exc}") from exc
    return True


def _as_str_tuple(raw: object, field_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise UserError(f"settings.toml: '{field_name}' must be a list of strings.")
    return tuple(item for item in raw if item.strip())


def _require_mapping(raw: object, section: str) -> dict[str, object]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise UserError(f"settings.toml: [{section}] must be a TOML table.")
    return raw


def _parse_profile(name: str, raw: object) -> ProfileConfig:
    if not isinstance(raw, dict):
        raise UserError(f"settings.toml: [profiles.{name}] must be a TOML table.")
    provider = raw.get("provider", "")
    if not isinstance(provider, str) or provider not in VALID_PROVIDERS:
        allowed = ", ".join(sorted(VALID_PROVIDERS))
        raise UserError(
            f"settings.toml: [profiles.{name}].provider must be one of {allowed} (got {provider!r})."
        )
    pdf_mode = str(raw.get("pdf_mode", "text"))
    if pdf_mode not in ("text", "file"):
        raise UserError(
            f"settings.toml: [profiles.{name}].pdf_mode must be 'text' or 'file' (got {pdf_mode!r})."
        )
    return ProfileConfig(
        name=name,
        provider=provider,
        model=str(raw.get("model", "")),
        host=str(raw.get("host", "")),
        api_key_env=str(raw.get("api_key_env", "")),
        pdf_mode=pdf_mode,
        web_search_tool=str(raw.get("web_search_tool", "web_search")),
        num_ctx=int(raw.get("num_ctx", 16384)),
        temperature=float(raw.get("temperature", 0.0)),
        think=bool(raw.get("think", False)),
        timeout_s=int(raw.get("timeout_s", 600)),
        max_file_mb=int(raw.get("max_file_mb", 20)),
        compact=bool(raw.get("compact", provider == "ollama")),
        mock_dir=str(raw.get("dir", "")),
        price_input_per_m=float(raw.get("price_input_per_m", 0.0)),
        price_cached_per_m=float(raw.get("price_cached_per_m", 0.0)),
        price_output_per_m=float(raw.get("price_output_per_m", 0.0)),
        price_web_per_call=float(raw.get("price_web_per_call", 0.0)),
    )


def load_settings(path: Path) -> Settings:
    """Load and validate ``settings.toml`` from ``path`` into a ``Settings`` dataclass."""
    if not path.is_file():
        raise UserError(
            f"Settings file not found: {path}. Run 'python -m compliance_agent init' first."
        )
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise UserError(f"Could not read {path}: {exc}") from exc

    raw_profiles = data.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise UserError(f"settings.toml ({path}) must define at least one [profiles.<name>] table.")

    try:
        profiles = {
            name: _parse_profile(name, table) for name, table in raw_profiles.items()
        }
    except (TypeError, ValueError) as exc:
        raise UserError(f"Invalid numeric setting in {path}: {exc}") from exc

    default_profile = data.get("default_profile", "")
    if not isinstance(default_profile, str) or not default_profile.strip():
        raise UserError(f"settings.toml ({path}) must set a non-empty 'default_profile'.")
    default_profile = default_profile.strip()
    if default_profile not in profiles:
        available = ", ".join(sorted(profiles))
        raise UserError(
            f"settings.toml ({path}): default_profile '{default_profile}' is not in [profiles] "
            f"({available})."
        )

    client_raw = _require_mapping(data.get("client"), "client")
    verify_raw = _require_mapping(data.get("verify"), "verify")
    redact_raw = _require_mapping(data.get("redact"), "redact")

    return Settings(
        default_profile=default_profile,
        client=ClientConfig(cloud_ok=bool(client_raw.get("cloud_ok", True))),
        verify=VerifyConfig(
            always=bool(verify_raw.get("always", False)),
            profile=str(verify_raw.get("profile", "")),
        ),
        redact=RedactConfig(
            names=_as_str_tuple(redact_raw.get("names"), "redact.names"),
            keep=_as_str_tuple(redact_raw.get("keep"), "redact.keep"),
            drop_images=bool(redact_raw.get("drop_images", True)),
            llm_profile=str(redact_raw.get("llm_profile", "local")),
        ),
        profiles=profiles,
    )


def resolve_profile(
    settings: Settings,
    profile_name: str | None = None,
    model: str | None = None,
) -> ProfileConfig:
    """Resolve the active AI profile, optionally overriding ``model`` for one run.

    # ported from legacy common.resolve_profile
    """
    profile = settings.get_profile(profile_name)
    chosen_model = (model or "").strip()
    if chosen_model and chosen_model != profile.model:
        if profile.provider == "mock":
            raise UserError("The mock profile has no model to choose.")
        return replace(profile, model=chosen_model)
    return profile


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def _toml_str_list(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(json.dumps(v) for v in values) + "]"


def _toml_profile_key(name: str) -> str:
    if name.replace("-", "").replace("_", "").isalnum():
        return name
    return json.dumps(name)


def save_settings(path: Path, settings: Settings) -> Path:
    """Validate and atomically write ``settings`` to ``settings.toml``."""
    if not settings.profiles:
        raise UserError("Settings must define at least one AI profile.")
    default_profile = settings.default_profile.strip()
    if not default_profile or default_profile not in settings.profiles:
        raise UserError(f"Default profile {default_profile!r} must be one of the configured profiles.")

    for name, prof in settings.profiles.items():
        if prof.provider not in VALID_PROVIDERS:
            allowed = ", ".join(sorted(VALID_PROVIDERS))
            raise UserError(f"Profile {name!r}: provider must be one of {allowed} (got {prof.provider!r}).")
        if prof.pdf_mode not in ("text", "file"):
            raise UserError(f"Profile {name!r}: pdf_mode must be 'text' or 'file' (got {prof.pdf_mode!r}).")

    lines = [
        "# Compliance Agent v2 settings.",
        "# Stored in your data folder (never committed to git).",
        "# API keys are NEVER stored here – use Windows Credential Manager (Settings -> Set API key).",
        "",
        f"default_profile = {json.dumps(default_profile)}",
        "",
        "[client]",
        f"cloud_ok = {_toml_bool(settings.client.cloud_ok)}",
        "",
        "[verify]",
        f"always = {_toml_bool(settings.verify.always)}",
        f"profile = {json.dumps(settings.verify.profile)}",
        "",
        "[redact]",
        f"names = {_toml_str_list(settings.redact.names)}",
        f"keep = {_toml_str_list(settings.redact.keep)}",
        f"drop_images = {_toml_bool(settings.redact.drop_images)}",
        f"llm_profile = {json.dumps(settings.redact.llm_profile)}",
    ]

    for name, prof in settings.profiles.items():
        lines.extend([
            "",
            f"[profiles.{_toml_profile_key(name)}]",
            f"provider = {json.dumps(prof.provider)}",
            f"model = {json.dumps(prof.model)}",
        ])
        if prof.host:
            lines.append(f"host = {json.dumps(prof.host)}")
        if prof.api_key_env:
            lines.append(f"api_key_env = {json.dumps(prof.api_key_env)}")
        lines.append(f"pdf_mode = {json.dumps(prof.pdf_mode)}")
        if prof.web_search_tool:
            lines.append(f"web_search_tool = {json.dumps(prof.web_search_tool)}")
        if prof.provider == "ollama" or prof.num_ctx != 16384:
            lines.append(f"num_ctx = {int(prof.num_ctx)}")
        if prof.provider == "ollama" or prof.temperature != 0.0:
            lines.append(f"temperature = {float(prof.temperature)}")
        if prof.provider == "ollama" or prof.think:
            lines.append(f"think = {_toml_bool(prof.think)}")
        lines.append(f"timeout_s = {int(prof.timeout_s)}")
        if prof.provider == "openai" or prof.max_file_mb != 20:
            lines.append(f"max_file_mb = {int(prof.max_file_mb)}")
        lines.append(f"compact = {_toml_bool(prof.compact)}")
        if prof.mock_dir:
            lines.append(f"dir = {json.dumps(prof.mock_dir)}")
        if prof.provider == "openai" or any((
            prof.price_input_per_m,
            prof.price_cached_per_m,
            prof.price_output_per_m,
            prof.price_web_per_call,
        )):
            lines.extend([
                f"price_input_per_m = {float(prof.price_input_per_m)}",
                f"price_cached_per_m = {float(prof.price_cached_per_m)}",
                f"price_output_per_m = {float(prof.price_output_per_m)}",
                f"price_web_per_call = {float(prof.price_web_per_call)}",
            ])

    content = "\n".join(lines) + "\n"
    try:
        atomic_write_text(path, content)
    except OSError as exc:
        raise UserError(f"Could not write settings file at {path}: {exc}") from exc
    return path
