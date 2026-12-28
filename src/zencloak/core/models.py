import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from .fingerprint import (
    DEVICE_MEMORIES,
    HARDWARE_CONCURRENCIES,
    HUMAN_PRESETS,
    SUPPORTED_SCREENS,
)
from .identifiers import ID_PATTERN
from .proxy_uri import validate_rotation_url
from .totp import normalize_totp_secret

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_LOCAL_HOSTS = {"localhost", "127.0.0.1"}


def _default_scheme(value: str) -> str:
    host_part = value.split("/", 1)[0]
    host = host_part.split(":", 1)[0].lower()
    return "http://" if host in _LOCAL_HOSTS else "https://"


def normalize_start_url(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if _SCHEME_RE.match(value):
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("仅支持 http/https URL")
        return value
    value = _default_scheme(value) + value
    return value


class ProxySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["http", "socks5"]
    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)
    username: str = ""
    password: str = ""


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=ID_PATTERN)
    name: str = Field(min_length=1, max_length=32)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    notes: str = ""
    favorite: bool = False
    account_status: Literal["", "normal", "verify", "limited", "banned"] = ""
    totp_key: str | None = None
    has_totp: bool = False
    # Free-form labels for grouping and filtering the list. Kept as plain
    # strings rather than IDs: there is no tag registry to keep in sync, and a
    # tag that no profile carries simply stops existing.
    tags: list[str] = Field(default_factory=list)
    seed: int = Field(ge=10000, le=99999)
    kernel: Literal["cloak", "camoufox", "chrome"] = "cloak"
    timezone: str = Field(min_length=1)
    locale: str = Field(min_length=1)
    platform: Literal["windows"] = "windows"
    screen_width: int
    screen_height: int
    hardware_concurrency: int
    device_memory: int
    user_agent: str | None = None
    proxy: ProxySettings | None = None
    proxy_enabled: bool = False
    proxy_mode: Literal["manual", "mihomo"] = "mihomo"
    proxy_subscription_id: str | None = None
    proxy_region: str | None = None
    proxy_node: str | None = None
    proxy_rotation_url: str | None = None
    proxy_auto_failover: bool = False
    # Built-in mihomo runs in rule mode: mainland domains and private ranges
    # go DIRECT (operating mainland sites from a US exit is slow and a
    # risk-control signal), everything else rides the selected node. Turn
    # off to restore global mode - every connection through the node.
    cn_direct: bool = True
    humanize: bool = False
    human_preset: Literal["default", "careful", "quick"] = "default"
    # When set, launching looks up the egress timezone and adopts it for this
    # session instead of trusting the stored value. The consistency check
    # already reported the mismatch; this applies the fix automatically rather
    # than making the user click through it every time.
    auto_timezone: bool = False
    translate_button: bool = False
    cdp_attach: bool = False
    spoof_voices: bool = True
    # Where downloaded files land. Empty means the per-profile default under
    # the data root, which is easy to lose track of; the UI lets the user pick
    # any folder on the machine instead.
    download_dir: str | None = None
    # Where exports (profile JSON, cookie files) are written. Empty means the
    # shared <data root>/exports. Deliberately the same shape and validation as
    # download_dir, so the two controls behave identically.
    export_dir: str | None = None
    start_url: str | None = None
    headless: bool = False
    created_at: str
    updated_at: str

    @field_validator("proxy_rotation_url")
    @classmethod
    def check_rotation_url(cls, value: str | None) -> str | None:
        return validate_rotation_url(value)

    @field_validator("totp_key")
    @classmethod
    def check_totp_key(cls, value: str | None) -> str | None:
        return normalize_totp_secret(value)

    @model_validator(mode="after")
    def sync_has_totp(self) -> "Profile":
        self.has_totp = bool(self.totp_key)
        return self

    @field_validator("kernel", mode="before")
    @classmethod
    def migrate_legacy_kernel(cls, value: str) -> str:
        """Map retired ``chromium`` kernel IDs from older profiles/backups to ``chrome``."""
        if value == "chromium":
            return "chrome"
        return value

    @field_validator("hardware_concurrency")
    @classmethod
    def hardware_concurrency_supported(cls, value: int) -> int:
        if value not in HARDWARE_CONCURRENCIES:
            raise ValueError("Unsupported hardware concurrency")
        return value

    @field_validator("device_memory")
    @classmethod
    def device_memory_supported(cls, value: int) -> int:
        if value not in DEVICE_MEMORIES:
            raise ValueError("Unsupported device memory")
        return value

    @field_validator("human_preset")
    @classmethod
    def human_preset_supported(cls, value: str) -> str:
        if value not in HUMAN_PRESETS:
            raise ValueError("Unsupported human preset")
        return value

    @field_validator("start_url")
    @classmethod
    def normalize_start_url(cls, value: str | None) -> str | None:
        return normalize_start_url(value)

    @field_validator("download_dir", "export_dir")
    @classmethod
    def normalize_dir(cls, value: str | None, info: ValidationInfo) -> str | None:
        """Blank means "use the default location".

        Shared by the download and export folders: both are a user-chosen
        absolute path that may not exist yet, and both want the same
        normalisation - Explorer's "copy as path" adds quotes, and a
        whitespace-only value should mean "default" rather than a folder named
        with spaces.

        The path is deliberately not required to exist: a user may pick a
        folder before creating it, and the writer creates it on demand.
        """
        label = "下载目录" if info.field_name == "download_dir" else "导出目录"
        if value is None:
            return None
        text = value.strip().strip('"')
        if not text:
            return None
        if "\x00" in text:
            raise ValueError(f"{label}包含非法字符")
        candidate = Path(text)
        if not candidate.is_absolute():
            raise ValueError(f"{label}必须是绝对路径")
        return str(candidate)

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, value: list[str]) -> list[str]:
        """Trim, drop blanks, de-duplicate case-insensitively, and cap the list.

        Order is preserved so the UI shows tags in the order they were added.
        Comparison is case-insensitive but the first spelling wins, which keeps
        "US" and "us" from both showing up as separate chips.
        """
        if value is None:
            return []
        seen: set[str] = set()
        result: list[str] = []
        for item in value:
            text = str(item).strip()
            if not text or len(text) > 24:
                continue
            key = text.casefold()
            if key in seen:
                continue
            seen.add(key)
            result.append(text)
        if len(result) > 20:
            raise ValueError("标签数量不能超过 20 个")
        return result

    @model_validator(mode="after")
    def screen_pair_supported(self) -> "Profile":
        if (self.screen_width, self.screen_height) not in SUPPORTED_SCREENS:
            raise ValueError("Unsupported screen size")
        return self
