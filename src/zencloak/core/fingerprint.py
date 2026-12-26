import random

DEFAULT_COLORS = (
    "#ef4444",
    "#f97316",
    "#eab308",
    "#22c55e",
    "#06b6d4",
    "#3b82f6",
    "#a855f7",
)
SUPPORTED_SCREENS = (
    (1366, 768),
    (1440, 900),
    (1536, 864),
    (1920, 1080),
    (2560, 1440),
)
HARDWARE_CONCURRENCIES = (2, 4, 8, 12, 16)
DEVICE_MEMORIES = (4, 8, 16, 32)
HUMAN_PRESETS = ("default", "careful", "quick")


def generate_seed(rng: random.Random | None = None) -> int:
    """Return a stable fingerprint seed between 10000 and 99999."""
    return int((rng or random).randint(10000, 99999))


def normalize_screen(width: int, height: int) -> dict:
    """Return a supported screen pair or raise ValueError."""
    pair = (int(width), int(height))
    if pair not in SUPPORTED_SCREENS:
        raise ValueError(f"Unsupported screen size: {width}x{height}")
    return {"screen_width": pair[0], "screen_height": pair[1]}


def default_profile_draft() -> dict:
    """Return the personal default profile used on first launch."""
    return {
        "name": "本地档案",
        "color": DEFAULT_COLORS[0],
        "notes": "",
        "seed": generate_seed(),
        "timezone": "Asia/Shanghai",
        "locale": "zh-CN",
        "platform": "windows",
        "screen_width": 1920,
        "screen_height": 1080,
        "hardware_concurrency": 8,
        "device_memory": 16,
        "user_agent": None,
        "proxy": None,
        "proxy_enabled": False,
        "proxy_mode": "mihomo",
        "proxy_subscription_id": None,
        "proxy_region": None,
        "proxy_node": None,
        "humanize": False,
        "human_preset": "default",
        "start_url": "https://www.baidu.com",
        "headless": False,
    }


def _nearest_supported(value: int, options: tuple[int, ...]) -> int:
    return min(options, key=lambda opt: abs(opt - value))


def _nearest_screen(width: int, height: int) -> tuple[int, int]:
    return min(
        SUPPORTED_SCREENS,
        key=lambda pair: abs(pair[0] - width) + abs(pair[1] - height),
    )


def clone_local_profile_draft(name: str = "本机克隆档案") -> dict:
    """Build a realistic profile draft cloned from the host machine's hardware/screen/locale (R6)."""
    import locale as locale_mod
    import os

    draft = default_profile_draft()
    draft["name"] = (name or "本机克隆档案").strip()[:40] or "本机克隆档案"

    # CPU cores
    cores = os.cpu_count() or 8
    draft["hardware_concurrency"] = _nearest_supported(cores, HARDWARE_CONCURRENCIES)

    # RAM (GB)
    try:
        import psutil

        ram_gb = max(1, round(psutil.virtual_memory().total / (1024**3)))
        draft["device_memory"] = _nearest_supported(ram_gb, DEVICE_MEMORIES)
    except Exception:  # noqa: BLE001
        pass

    # Screen dimensions (Windows primary monitor)
    try:
        import ctypes

        u32 = ctypes.WinDLL("user32", use_last_error=True)
        sw = int(u32.GetSystemMetrics(0))
        sh = int(u32.GetSystemMetrics(1))
        if sw >= 800 and sh >= 600:
            mw, mh = _nearest_screen(sw, sh)
            draft["screen_width"] = mw
            draft["screen_height"] = mh
    except Exception:  # noqa: BLE001
        pass

    # Host locale (best-effort)
    try:
        sys_loc = locale_mod.getlocale()[0] or ""
        if sys_loc:
            norm = sys_loc.replace("_", "-")
            if norm.lower().startswith("zh"):
                draft["locale"] = "zh-CN"
            elif norm.lower().startswith("en"):
                draft["locale"] = "en-US"
    except Exception:  # noqa: BLE001
        pass

    return draft
