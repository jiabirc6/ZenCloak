import base64
import json

import pytest

from zencloak.core.proxy_uri import (
    is_proxy_uri_input,
    parse_proxy_uri,
    parse_proxy_uris,
    validate_rotation_url,
)


def test_parse_vless_reality_with_prefix_name():
    uri = (
        "美国住宅 | vless://11111111-1111-1111-1111-111111111111@1.2.3.4:443"
        "?security=reality&sni=www.apple.com&fp=chrome&pbk=PUBKEY123&sid=abcd"
        "&type=tcp&flow=xtls-rprx-vision#ignored"
    )
    node = parse_proxy_uri(uri)
    assert node["name"] == "美国住宅"
    assert node["type"] == "vless"
    assert node["server"] == "1.2.3.4"
    assert node["port"] == 443
    assert node["tls"] is True
    assert node["servername"] == "www.apple.com"
    assert node["client-fingerprint"] == "chrome"
    assert node["flow"] == "xtls-rprx-vision"
    assert node["reality-opts"] == {"public-key": "PUBKEY123", "short-id": "abcd"}


def test_parse_vmess_and_ss_and_hy2_and_tuic_and_socks5():
    vmess_payload = base64.b64encode(
        json.dumps(
            {
                "v": "2",
                "ps": "日本WS",
                "add": "jp.example.com",
                "port": "443",
                "id": "22222222-2222-2222-2222-222222222222",
                "aid": "0",
                "net": "ws",
                "path": "/ws",
                "host": "jp.example.com",
                "tls": "tls",
            }
        ).encode("utf-8")
    ).decode("ascii")
    vmess = parse_proxy_uri(f"vmess://{vmess_payload}")
    assert vmess["type"] == "vmess"
    assert vmess["name"] == "日本WS"
    assert vmess["network"] == "ws"
    assert vmess["ws-opts"]["path"] == "/ws"

    ss_creds = base64.b64encode(b"aes-256-gcm:secret-pass").decode("ascii")
    ss = parse_proxy_uri(f"ss://{ss_creds}@sg.example.com:8388#%E6%96%B0%E5%8A%A0%E5%9D%A1")
    assert ss["type"] == "ss"
    assert ss["name"] == "新加坡"
    assert ss["cipher"] == "aes-256-gcm"
    assert ss["password"] == "secret-pass"

    hy2 = parse_proxy_uri("hy2://pw123@uk.example.com:443?sni=bing.com&insecure=1#英国")
    assert hy2["type"] == "hysteria2"
    assert hy2["name"] == "英国"
    assert hy2["skip-cert-verify"] is True

    tuic = parse_proxy_uri(
        "tuic://uuid1:pass1@de.example.com:8443?congestion_control=bbr&alpn=h3#德国"
    )
    assert tuic["type"] == "tuic"
    assert tuic["congestion-controller"] == "bbr"
    assert tuic["alpn"] == ["h3"]

    socks = parse_proxy_uri("socks5://user:pass@1.2.3.4:1080#家宽")
    assert socks["type"] == "socks5"
    assert socks["username"] == "user"
    assert socks["password"] == "pass"


def test_parse_proxy_uris_deduplicates_names_and_detects_input():
    text = (
        "# comment\n"
        "socks5://u:p@1.2.3.4:1080#节点A\n"
        "http://u:p@1.2.3.5:8080#节点A\n"
    )
    assert is_proxy_uri_input(text) is True
    assert is_proxy_uri_input("proxies:\n  - name: a\n") is False
    nodes = parse_proxy_uris(text)
    assert [n["name"] for n in nodes] == ["节点A", "节点A (2)"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.com/rotate",
        "http://localhost/rotate",
        "http://127.0.0.1:8080/rotate",
        "http://192.168.31.1/rotate",
        "http://10.0.0.1/rotate",
        "http://100.64.0.1/rotate",
        "https://nas.local/rotate",
    ],
)
def test_validate_rotation_url_blocks_ssrf(bad_url):
    with pytest.raises(ValueError):
        validate_rotation_url(bad_url)


def test_validate_rotation_url_accepts_public_and_blank():
    assert validate_rotation_url("") is None
    assert validate_rotation_url(None) is None
    assert (
        validate_rotation_url("https://api.proxyprovider.com/rotate?token=abc")
        == "https://api.proxyprovider.com/rotate?token=abc"
    )
