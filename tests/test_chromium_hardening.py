import json

from zencloak.core.chromium_hardening import (
    build_accept_lang_value,
    build_fail_closed_proxy_args,
    build_memory_saver_args,
    clear_profile_caches,
    merge_enable_features,
    write_native_preferences,
)


def test_accept_lang_value():
    assert build_accept_lang_value("zh-HK") == "zh-HK,zh"
    assert build_accept_lang_value("en") == "en"
    assert build_accept_lang_value(None) == "en-US,en"


def test_fail_closed_proxy_args_loopback_and_remote_host():
    loopback_args = build_fail_closed_proxy_args()
    assert "--disable-quic" in loopback_args
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in loopback_args
    assert "--webrtc-ip-handling-policy=disable_non_proxied_udp" in loopback_args
    assert "--proxy-bypass-list=<-loopback>" in loopback_args
    assert "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost" in loopback_args

    remote_args = build_fail_closed_proxy_args("proxy.example.com")
    assert (
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost, EXCLUDE proxy.example.com"
        in remote_args
    )


def test_memory_saver_and_feature_merge():
    args = build_memory_saver_args()
    assert "--renderer-process-limit=4" in args
    assert "--disk-cache-size=104857600" in args
    assert "--media-cache-size=52428800" in args
    merged = merge_enable_features(["Translate", "HighEfficiencyModeAvailable"])
    assert merged == "--enable-features=Translate,HighEfficiencyModeAvailable,MemorySaverModeAvailable"


def test_write_native_preferences_creates_local_state_and_prefs(tmp_path):
    profile_dir = tmp_path / "aaaaaaaaaaaa"
    write_native_preferences(
        profile_dir,
        enforce_webrtc_fail_closed=True,
        locale="ja-JP",
        profile_name="日本主号",
    )

    local_state = json.loads((profile_dir / "Local State").read_text(encoding="utf-8"))
    assert local_state["password_manager"]["os_password_blank"] is False

    # Existing Local State must never be overwritten
    (profile_dir / "Local State").write_text('{"custom": 1}', encoding="utf-8")
    write_native_preferences(
        profile_dir,
        enforce_webrtc_fail_closed=True,
        locale="ja-JP",
        profile_name="日本主号",
    )
    assert json.loads((profile_dir / "Local State").read_text(encoding="utf-8")) == {"custom": 1}

    prefs = json.loads((profile_dir / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert prefs["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    assert prefs["webrtc"]["multiple_routes_enabled"] is False
    assert prefs["webrtc"]["nonproxied_udp_enabled"] is False
    assert prefs["intl"]["accept_languages"] == "ja-JP,ja"
    assert prefs["profile"]["name"] == "日本主号"


def test_clear_profile_caches_preserves_cookies(tmp_path):
    profile_dir = tmp_path / "aaaaaaaaaaaa"
    default_dir = profile_dir / "Default"
    (default_dir / "Cache").mkdir(parents=True)
    (default_dir / "Cache" / "data_0").write_text("cached", encoding="utf-8")
    (default_dir / "Code Cache").mkdir(parents=True)
    (profile_dir / "GrShaderCache").mkdir(parents=True)
    cookies_file = default_dir / "Cookies"
    cookies_file.write_text("keep-me", encoding="utf-8")

    removed = clear_profile_caches(profile_dir)
    assert removed == 3
    assert not (default_dir / "Cache").exists()
    assert not (default_dir / "Code Cache").exists()
    assert not (profile_dir / "GrShaderCache").exists()
    assert cookies_file.read_text(encoding="utf-8") == "keep-me"
