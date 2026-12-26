"""Multi-protocol proxy URI parser and SSRF-safe proxy rotation URL validator.

Converts single-line or batch share links (``vless://``, ``vmess://``,
``trojan://``, ``ss://``, ``hy2://``, ``hysteria2://``, ``tuic://``,
``socks5://``, ``http://``, ``https://``) into standard Mihomo ``proxies``
entries so self-hosted/residential nodes share the exact same speed-test and
``cn_direct`` split-tunneling pipeline as YAML subscriptions.
"""

from __future__ import annotations

import base64
import ipaddress
import json
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

_URI_SCHEMES = (
    "vless://",
    "vmess://",
    "trojan://",
    "ss://",
    "hy2://",
    "hysteria2://",
    "tuic://",
    "socks5://",
    "socks5h://",
    "socks://",
    "http://",
    "https://",
)

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _decode_b64(raw: str) -> str:
    cleaned = raw.strip().replace("-", "+").replace("_", "/")
    pad = len(cleaned) % 4
    if pad:
        cleaned += "=" * (4 - pad)
    return base64.b64decode(cleaned).decode("utf-8")


def _parse_bool_flag(values: dict[str, list[str]], *keys: str) -> bool:
    for key in keys:
        vals = values.get(key)
        if not vals:
            continue
        raw = vals[0].strip().lower()
        if raw in {"1", "true", "yes", "on"}:
            return True
        if raw in {"0", "false", "no", "off"}:
            return False
    return False


def _first(values: dict[str, list[str]], *keys: str, default: str = "") -> str:
    for key in keys:
        vals = values.get(key)
        if vals and vals[0].strip():
            return vals[0].strip()
    return default


def _validate_port(port_val: Any) -> int:
    try:
        port = int(port_val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"代理端口无效: {port_val!r}") from exc
    if port < 1 or port > 65535:
        raise ValueError(f"代理端口超出范围 (1-65535): {port}")
    return port


def _validate_server(host: str | None) -> str:
    if not host or not host.strip():
        raise ValueError("代理服务器地址不能为空")
    cleaned = host.strip().strip("[]")
    if _has_control_chars(cleaned) or any(ch.isspace() for ch in cleaned):
        raise ValueError("代理服务器地址包含非法字符")
    return cleaned


def _split_alpn(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _apply_transport_opts(node: dict[str, Any], qs: dict[str, list[str]], net_type: str) -> None:
    network = net_type.strip().lower()
    if not network or network == "tcp":
        return
    node["network"] = network
    path_val = _first(qs, "path", default="/")
    host_val = _first(qs, "host")
    if network in {"ws", "httpupgrade"}:
        ws_opts: dict[str, Any] = {"path": path_val}
        if host_val:
            ws_opts["headers"] = {"Host": host_val}
        node["ws-opts"] = ws_opts
    elif network == "grpc":
        service = _first(qs, "serviceName", "servicename", "path")
        if service:
            node["grpc-opts"] = {"grpc-service-name": service}
    elif network == "h2":
        h2_opts: dict[str, Any] = {"path": path_val}
        if host_val:
            h2_opts["host"] = [h.strip() for h in host_val.split(",") if h.strip()]
        node["h2-opts"] = h2_opts


def _parse_vmess(uri: str, explicit_name: str | None) -> dict[str, Any]:
    encoded = uri[len("vmess://") :].split("#", 1)[0].strip()
    if not encoded:
        raise ValueError("vmess 链接内容为空")
    try:
        data = json.loads(_decode_b64(encoded))
    except Exception as exc:
        raise ValueError(f"vmess 链接解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("vmess 配置格式无效")
    server = _validate_server(str(data.get("add") or ""))
    port = _validate_port(data.get("port"))
    uuid = str(data.get("id") or "").strip()
    if not uuid:
        raise ValueError("vmess 缺少 uuid")
    name = explicit_name or str(data.get("ps") or "").strip() or f"{server}:{port}"
    node: dict[str, Any] = {
        "name": name,
        "type": "vmess",
        "server": server,
        "port": port,
        "uuid": uuid,
        "alterId": int(data.get("aid") or 0),
        "cipher": str(data.get("scy") or "auto"),
        "udp": True,
    }
    if str(data.get("tls") or "").lower() == "tls":
        node["tls"] = True
        sni = str(data.get("sni") or data.get("host") or "").strip()
        if sni:
            node["servername"] = sni
        if data.get("alpn"):
            node["alpn"] = _split_alpn(str(data["alpn"]))
    net_type = str(data.get("net") or "tcp").lower()
    if net_type and net_type != "tcp":
        qs = {
            "path": [str(data.get("path") or "/")],
            "host": [str(data.get("host") or "")],
        }
        _apply_transport_opts(node, qs, net_type)
    return node


def _parse_ss(uri: str, explicit_name: str | None) -> dict[str, Any]:
    body, _, frag = uri[len("ss://") :].partition("#")
    remark = explicit_name or (unquote(frag).strip() if frag else "")
    body = body.split("?", 1)[0].strip()
    if not body:
        raise ValueError("ss 链接内容为空")

    if "@" in body:
        userinfo, hostport = body.rsplit("@", 1)
        if ":" not in userinfo:
            userinfo = _decode_b64(userinfo)
        method, _, password = userinfo.partition(":")
    else:
        decoded = _decode_b64(body)
        if "@" not in decoded:
            raise ValueError("ss 链接格式无效")
        userinfo, hostport = decoded.rsplit("@", 1)
        method, _, password = userinfo.partition(":")

    if not method or not password:
        raise ValueError("ss 缺少加密方式或密码")
    parsed_hp = urlsplit(f"//{hostport}")
    server = _validate_server(parsed_hp.hostname)
    port = _validate_port(parsed_hp.port)
    return {
        "name": remark or f"{server}:{port}",
        "type": "ss",
        "server": server,
        "port": port,
        "cipher": method,
        "password": password,
        "udp": True,
    }


def _parse_vless_or_trojan(uri: str, scheme: str, explicit_name: str | None) -> dict[str, Any]:
    parsed = urlsplit(uri)
    server = _validate_server(parsed.hostname)
    port = _validate_port(parsed.port)
    cred = unquote(parsed.username or "").strip()
    if not cred:
        raise ValueError(f"{scheme} 缺少认证凭据")
    qs = parse_qs(parsed.query, keep_blank_values=False)
    name = explicit_name or unquote(parsed.fragment or "").strip() or f"{server}:{port}"

    node: dict[str, Any] = {
        "name": name,
        "type": scheme,
        "server": server,
        "port": port,
        "udp": True,
    }
    if scheme == "vless":
        node["uuid"] = cred
        flow = _first(qs, "flow")
        if flow:
            node["flow"] = flow
    else:
        node["password"] = cred

    security = _first(qs, "security", default="tls" if scheme == "trojan" else "")
    if security.lower() in {"tls", "reality"} or scheme == "trojan":
        if security.lower() != "none":
            node["tls"] = True
    sni = _first(qs, "sni", "peer")
    if sni:
        node["servername" if scheme == "vless" else "sni"] = sni
    fp = _first(qs, "fp")
    if fp:
        node["client-fingerprint"] = fp
    alpn = _first(qs, "alpn")
    if alpn:
        node["alpn"] = _split_alpn(alpn)
    if _parse_bool_flag(qs, "allowInsecure", "insecure", "allow_insecure"):
        node["skip-cert-verify"] = True

    if security.lower() == "reality":
        pbk = _first(qs, "pbk")
        if not pbk:
            raise ValueError("VLESS Reality 缺少公钥 pbk 参数")
        reality_opts: dict[str, str] = {"public-key": pbk}
        sid = _first(qs, "sid")
        if sid:
            reality_opts["short-id"] = sid
        node["reality-opts"] = reality_opts

    _apply_transport_opts(node, qs, _first(qs, "type", default="tcp"))
    return node


def _parse_hy2(uri: str, explicit_name: str | None) -> dict[str, Any]:
    parsed = urlsplit(uri)
    server = _validate_server(parsed.hostname)
    port = _validate_port(parsed.port or 443)
    password = unquote(parsed.username or "").strip()
    if parsed.password:
        password = f"{password}:{unquote(parsed.password)}"
    if not password:
        raise ValueError("hysteria2 缺少认证密码")
    qs = parse_qs(parsed.query, keep_blank_values=False)
    name = explicit_name or unquote(parsed.fragment or "").strip() or f"{server}:{port}"
    node: dict[str, Any] = {
        "name": name,
        "type": "hysteria2",
        "server": server,
        "port": port,
        "password": password,
    }
    sni = _first(qs, "sni")
    if sni:
        node["sni"] = sni
    obfs = _first(qs, "obfs")
    if obfs:
        node["obfs"] = obfs
        obfs_pw = _first(qs, "obfs-password")
        if obfs_pw:
            node["obfs-password"] = obfs_pw
    alpn = _first(qs, "alpn")
    if alpn:
        node["alpn"] = _split_alpn(alpn)
    if _parse_bool_flag(qs, "insecure", "allowInsecure"):
        node["skip-cert-verify"] = True
    return node


def _parse_tuic(uri: str, explicit_name: str | None) -> dict[str, Any]:
    parsed = urlsplit(uri)
    server = _validate_server(parsed.hostname)
    port = _validate_port(parsed.port or 443)
    uuid = unquote(parsed.username or "").strip()
    password = unquote(parsed.password or "").strip()
    if not uuid or not password:
        raise ValueError("tuic 缺少 uuid 或密码")
    qs = parse_qs(parsed.query, keep_blank_values=False)
    name = explicit_name or unquote(parsed.fragment or "").strip() or f"{server}:{port}"
    node: dict[str, Any] = {
        "name": name,
        "type": "tuic",
        "server": server,
        "port": port,
        "uuid": uuid,
        "password": password,
    }
    sni = _first(qs, "sni")
    if sni:
        node["sni"] = sni
    cc = _first(qs, "congestion_control", "congestion-control")
    if cc:
        node["congestion-controller"] = cc
    udp_mode = _first(qs, "udp_relay_mode", "udp-relay-mode")
    if udp_mode:
        node["udp-relay-mode"] = udp_mode
    alpn = _first(qs, "alpn")
    if alpn:
        node["alpn"] = _split_alpn(alpn)
    if _parse_bool_flag(qs, "allow_insecure", "insecure"):
        node["skip-cert-verify"] = True
    return node


def _parse_standard_proxy(uri: str, scheme: str, explicit_name: str | None) -> dict[str, Any]:
    parsed = urlsplit(uri)
    server = _validate_server(parsed.hostname)
    port = _validate_port(parsed.port)
    node_type = "socks5" if scheme in {"socks5", "socks5h", "socks"} else "http"
    name = explicit_name or unquote(parsed.fragment or "").strip() or f"{server}:{port}"
    node: dict[str, Any] = {
        "name": name,
        "type": node_type,
        "server": server,
        "port": port,
    }
    if node_type == "socks5":
        node["udp"] = True
    if scheme == "https":
        node["tls"] = True
    if parsed.username:
        node["username"] = unquote(parsed.username)
    if parsed.password:
        node["password"] = unquote(parsed.password)
    return node


def _strip_optional_name_prefix(line: str) -> tuple[str | None, str]:
    if "|" in line:
        left, right = line.split("|", 1)
        candidate_uri = right.strip()
        if candidate_uri.lower().startswith(_URI_SCHEMES):
            return (left.strip() or None), candidate_uri
    return None, line


def parse_proxy_uri(line: str) -> dict[str, Any]:
    """Parse one share link (optional ``Name | URI``) into a Mihomo proxy dict."""
    raw = line.strip()
    if not raw or _has_control_chars(raw):
        raise ValueError("代理链接不能为空或包含控制字符")
    explicit_name, uri = _strip_optional_name_prefix(raw)
    lower = uri.lower()
    if lower.startswith("vmess://"):
        return _parse_vmess(uri, explicit_name)
    if lower.startswith("ss://"):
        return _parse_ss(uri, explicit_name)
    if lower.startswith("vless://"):
        return _parse_vless_or_trojan(uri, "vless", explicit_name)
    if lower.startswith("trojan://"):
        return _parse_vless_or_trojan(uri, "trojan", explicit_name)
    if lower.startswith(("hy2://", "hysteria2://")):
        return _parse_hy2(uri, explicit_name)
    if lower.startswith("tuic://"):
        return _parse_tuic(uri, explicit_name)
    for scheme in ("socks5://", "socks5h://", "socks://", "https://", "http://"):
        if lower.startswith(scheme):
            return _parse_standard_proxy(uri, scheme[:-3], explicit_name)
    raise ValueError(f"不支持的代理协议链接: {raw[:40]}")


def is_proxy_uri_input(text: str) -> bool:
    """Return True if ``text`` looks like one or more proxy URIs rather than YAML."""
    lines = [
        ln.strip()
        for ln in text.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    if not lines:
        return False
    first_line = lines[0]
    if first_line.startswith(("proxies:", "proxy-providers:", "port:", "mixed-port:")):
        return False
    _, uri = _strip_optional_name_prefix(first_line)
    return uri.lower().startswith(_URI_SCHEMES)


def parse_proxy_uris(text: str) -> list[dict[str, Any]]:
    """Parse multi-line proxy URIs into deduplicated Mihomo proxy dicts."""
    nodes: list[dict[str, Any]] = []
    seen_names: dict[str, int] = {}
    for line in text.splitlines():
        trimmed = line.strip()
        if not trimmed or trimmed.startswith("#"):
            continue
        node = parse_proxy_uri(trimmed)
        base_name = str(node["name"])[:64]
        count = seen_names.get(base_name, 0) + 1
        seen_names[base_name] = count
        if count > 1:
            node["name"] = f"{base_name} ({count})"
        else:
            node["name"] = base_name
        nodes.append(node)
    if not nodes:
        raise ValueError("未解析到有效代理节点")
    return nodes


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_unspecified
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or (ip_obj.version == 4 and ip_obj in _CGNAT_NET)
    )


def validate_public_http_url(
    value: str,
    *,
    label: str = "链接",
    resolve_dns: bool = True,
) -> str:
    """Validate an http/https URL and block localhost/private/CGNAT targets."""
    import socket

    trimmed = str(value or "").strip()
    if not trimmed or len(trimmed) > 2048 or _has_control_chars(trimmed):
        raise ValueError(f"{label}格式无效")
    parsed = urlsplit(trimmed)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"{label}仅支持 http 或 https 协议")
    host = parsed.hostname.strip().strip("[]").lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError(f"{label}禁止指向本机或内网域名")
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if _is_blocked_ip(ip_obj):
            raise ValueError(f"{label}禁止指向本机或内网 IP")
        return trimmed
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError:
            # DNS resolution may fail when egress goes through an upstream proxy;
            # keep hostname validation intact without breaking proxy-routed fetches.
            return trimmed
        for info in infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            try:
                resolved_ip = ipaddress.ip_address(sockaddr[0])
            except ValueError:
                continue
            if _is_blocked_ip(resolved_ip):
                raise ValueError(f"{label}解析到内网或本机地址，已拒绝访问")
    return trimmed


def validate_rotation_url(value: str | None, *, resolve_dns: bool = False) -> str | None:
    """Validate an optional HTTP/HTTPS proxy IP rotation URL, blocking SSRF targets."""
    if value is None:
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > 1024 or _has_control_chars(trimmed):
        raise ValueError("换 IP 链接格式无效")
    return validate_public_http_url(trimmed, label="换 IP 链接", resolve_dns=resolve_dns)
