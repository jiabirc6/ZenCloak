import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .identifiers import require_id, resolve_within
from .proxy_runtime import ProxyHandle, allocate_ports
from .subscriptions import infer_region, load_nodes

MIHOMO_VERSION = "v1.19.29"
MIHOMO_DOWNLOAD_URL = (
    "https://github.com/MetaCubeX/mihomo/releases/download/"
    f"{MIHOMO_VERSION}/mihomo-windows-amd64-{MIHOMO_VERSION}.zip"
)


class MihomoError(RuntimeError):
    """Raised when the mihomo core cannot be prepared or started."""


MIHOMO_PID_FILE = "mihomo.pid"

# Mainland domains that must never leave through the proxy. Operating
# mainland sites (Taobao etc.) from a US exit is both slow and a
# risk-control signal for mainland accounts, so in cn-direct mode these are
# matched before the MATCH fallback. Deliberately a hand-curated list: the
# GeoIP/GeoSite databases would need a network download at first start and
# rule loading must not depend on that.
_CN_DIRECT_SUFFIXES = (
    # 阿里系（淘宝/天猫/支付宝/阿里云）
    "taobao.com", "tmall.com", "tmall.hk", "alibaba.com", "alibaba-inc.com",
    "1688.com", "alipay.com", "alipayobjects.com", "alicdn.com", "aliyuncs.com",
    "aliyun.com", "taobaocdn.com", "tbcdn.cn", "amap.com", "autonavi.com",
    # 京东 / 拼多多
    "jd.com", "jd.hk", "360buyimg.com", "jcloud.com",
    "pinduoduo.com", "yangkeduo.com", "pddpic.com",
    # 腾讯系
    "qq.com", "wechat.com", "weixin.com", "tencent.com", "gtimg.com",
    "myqcloud.com", "qcloud.com",
    # 百度系
    "baidu.com", "bdstatic.com", "bdimg.com", "bcebos.com", "baidubce.com",
    # B 站 / 知乎 / 微博 / 网易
    "bilibili.com", "biliapi.net", "biliapi.com", "hdslb.com", "bilivideo.com",
    "zhihu.com", "zhimg.com", "weibo.com", "weibo.cn", "sina.com.cn",
    "sinaimg.cn", "163.com", "126.net", "netease.com", "youdao.com",
    # 小米 / 本地生活 / 短视频 / 内容社区
    "mi.com", "xiaomi.com", "ele.me", "elemecdn.com", "meituan.com",
    "dianping.com", "meituan.net", "kuaishou.com", "gifshow.com",
    "yximgs.com", "douyin.com", "douyinpic.com", "douyinstatic.com",
    "bytedance.com", "zijieapi.com", "toutiao.com", "csdn.net",
    "jianshu.com", "juejin.cn",
    # 电商 / 社区补充（.com 域名的国内站，不落在上面任何后缀下）
    "goofish.com", "xiaohongshu.com", "xhscdn.com", "douban.com",
    "dewu.com", "poizon.com", "vip.com", "suning.com", "smzdm.com",
    "ctrip.com", "qunar.com", "trip.com", "fliggy.com", "maoyan.com",
    # 招聘 / 生活服务
    "zhipin.com", "liepin.com", "anjuke.com", "lianjia.com", "ke.com",
    # 长视频 / 门户 / 搜索 / 工具
    "iqiyi.com", "iqiyipic.com", "qiyipic.com", "sohu.com", "sogou.com",
    "so.com", "qihoo.com", "360.cn", "xunlei.com", "hupu.com",
    "coolapk.com",
    # 金融（.com 域名的大行）
    "cmbchina.com", "ccb.com", "abchina.com", "psbc.com", "cebbank.com",
)


def _terminate_mihomo_pid(pid: int) -> bool:
    """Kill a stale mihomo process by PID, verifying its image path first.

    Returns True if a mihomo process was terminated. A PID that no longer
    exists, or that now belongs to an unrelated process (PID reuse), is
    left untouched.
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    query_limited = 0x1000
    terminate = 0x0001
    handle = kernel32.OpenProcess(query_limited | terminate, False, int(pid))
    if not handle:
        return False
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return False
        if Path(buf.value).name.lower() != "mihomo.exe":
            return False
        return bool(kernel32.TerminateProcess(handle, 1))
    finally:
        kernel32.CloseHandle(handle)


def _default_bin_dir() -> Path:
    return Path.home() / ".zencloak" / "bin"


def _find_existing_binary(bin_dir: Path) -> Path | None:
    override = os.environ.get("ZENCLOAK_MIHOMO_BINARY")
    if override:
        path = Path(override)
        if path.exists():
            return path
    for name in ("mihomo.exe", "mihomo-windows-amd64.exe"):
        candidate = bin_dir / name
        if candidate.exists():
            if candidate.name != "mihomo.exe":
                target = bin_dir / "mihomo.exe"
                if not target.exists():
                    candidate.rename(target)
                return target
            return candidate
    return None


def _download_binary(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    handlers = (
        [urllib.request.ProxyHandler({"http": proxy, "https": proxy})]
        if proxy
        else []
    )
    opener = urllib.request.build_opener(*handlers)
    zip_path = bin_dir / "mihomo-download.zip"
    try:
        with opener.open(MIHOMO_DOWNLOAD_URL, timeout=60) as response:
            with zip_path.open("wb") as handle:
                shutil.copyfileobj(response, handle)
        with zipfile.ZipFile(zip_path) as archive:
            exe_names = [
                name
                for name in archive.namelist()
                if name.lower().endswith(".exe")
            ]
            if not exe_names:
                raise MihomoError("mihomo 压缩包中未找到可执行文件")
            target = bin_dir / "mihomo.exe"
            tmp_target = bin_dir / "mihomo.exe.tmp"
            with archive.open(exe_names[0]) as source, tmp_target.open("wb") as handle:
                shutil.copyfileobj(source, handle)
            tmp_target.replace(target)
        return target
    except Exception as exc:
        if isinstance(exc, MihomoError):
            raise
        raise MihomoError(f"mihomo 下载失败: {exc}") from exc
    finally:
        zip_path.unlink(missing_ok=True)


def ensure_binary(bin_dir: Path | None = None) -> Path:
    """Return a usable mihomo executable, downloading it when missing."""
    bin_dir = bin_dir or _default_bin_dir()
    existing = _find_existing_binary(bin_dir)
    if existing:
        return existing
    return _download_binary(bin_dir)


def generate_runtime_config(
    nodes: list[dict[str, Any]],
    ports: list[int],
    secret: str,
    cn_direct: bool = True,
) -> dict[str, Any]:
    """Build a minimal mihomo config for one profile.

    With ``cn_direct`` (the default) the core runs in rule mode: mainland
    domains and private ranges go DIRECT, everything else rides the GLOBAL
    group the user selects a node in. Without it the historical global-mode
    behaviour applies - every connection takes the selected node.
    """
    if len(ports) < 3:
        raise ValueError("需要 mixed/controller/dns 三个端口")
    mixed_port, controller_port, dns_port = ports
    names = [node["name"] for node in nodes]
    if cn_direct:
        mode = "rule"
        rules = [
            *(f"DOMAIN-SUFFIX,{domain},DIRECT" for domain in _CN_DIRECT_SUFFIXES),
            "DOMAIN-SUFFIX,cn,DIRECT",
            "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
            "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
            "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
            "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
            "MATCH,GLOBAL",
        ]
    else:
        mode = "global"
        rules = ["MATCH,GLOBAL"]
    return {
        "mixed-port": mixed_port,
        "allow-lan": False,
        "mode": mode,
        "log-level": "info",
        "external-controller": f"127.0.0.1:{controller_port}",
        "secret": secret,
        "dns": {
            "enable": True,
            "listen": f"127.0.0.1:{dns_port}",
            "nameserver": ["https://dns.alidns.com/dns-query"],
            "fallback": ["https://dns.google/dns-query"],
            "fallback-filter": {"geoip": False},
        },
        "proxies": nodes,
        "proxy-groups": [
            {"name": "GLOBAL", "type": "select", "proxies": names}
        ],
        "rules": rules,
    }


class ProxyManager:
    """Owns one mihomo process per running profile.

    Thread safety: the FastAPI endpoints run handlers in a worker thread pool,
    and ``test_nodes`` additionally fans out over its own pool, so ``start``
    and ``stop`` can be entered concurrently for the same profile ID. ``start``
    is a check-then-act spanning port allocation, config writing and process
    spawn, so it holds ``_lock`` for its whole duration; without that, two
    concurrent calls would each spawn a mihomo and the first process would
    leak with no handle left to reap it.
    """

    def __init__(self, data_root: str | Path, binary: Path | None = None) -> None:
        self.data_root = Path(data_root)
        self.binary = binary
        self._handles: dict[str, ProxyHandle] = {}
        self._lock = threading.RLock()

    def start(
        self,
        profile_id: str,
        nodes: list[dict[str, Any]],
        node_name: str | None = None,
        cn_direct: bool = True,
    ) -> ProxyHandle:
        # Resolve/download binary outside the manager lock so slow network
        # downloads never block status()/stop_all() for other profiles.
        binary = self.binary or ensure_binary()
        # RLock (not Lock): the failure path calls self.stop() while held.
        with self._lock:
            existing = self._handles.get(profile_id)
            if existing is not None:
                return existing

            ports = allocate_ports(3)
            secret = secrets.token_urlsafe(16)
            # The speed-test core is global and temporary, so it does not get a
            # profile directory (and is not held to the profile-ID format).
            work_dir = (
                self._speedtest_dir()
                if profile_id == self.SPEEDTEST_ID
                else (
                    self._speedtest_dir() / profile_id
                    if profile_id.startswith(self.SPEEDTEST_ID)
                    else self._runtime_dir(profile_id)
                )
            )
            work_dir.mkdir(parents=True, exist_ok=True)
            config = generate_runtime_config(
                nodes, ports, secret, cn_direct=cn_direct
            )
            config_path = work_dir / "config.yaml"
            config_path.write_text(
                yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )

            log_path = work_dir / "mihomo.log"
            log_handle = log_path.open("w", encoding="utf-8")
            try:
                process = subprocess.Popen(
                    [
                        str(binary),
                        "-d",
                        str(work_dir),
                        "-f",
                        str(config_path),
                    ],
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    creationflags=0x08000000,
                )
            except Exception:
                # Never strand the log descriptor when the spawn itself fails.
                log_handle.close()
                raise
            (work_dir / MIHOMO_PID_FILE).write_text(
                str(process.pid), encoding="ascii"
            )
            handle = ProxyHandle(
                profile_id=profile_id,
                mixed_port=ports[0],
                controller_port=ports[1],
                dns_port=ports[2],
                secret=secret,
                work_dir=work_dir,
                config_path=config_path,
                process=process,
                node=node_name,
                status="starting",
                started_at=datetime.now(timezone.utc).isoformat(),
                log_handle=log_handle,
            )
            self._handles[profile_id] = handle

            try:
                self._wait_ready(handle)
                if node_name:
                    self._select_node(handle, node_name)
                handle.status = "running"
                handle.error = None
            except Exception as exc:
                handle.status = "error"
                handle.error = f"{type(exc).__name__}: {exc}"
                self.stop(profile_id)
                raise MihomoError(handle.error) from exc
            return handle

    def stop(self, profile_id: str) -> None:
        with self._lock:
            handle = self._handles.pop(profile_id, None)
        if handle is None:
            return
        process = handle.process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        self._close_log(handle)
        try:
            (handle.work_dir / MIHOMO_PID_FILE).unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _close_log(handle: ProxyHandle) -> None:
        """Close the mihomo log descriptor exactly once."""
        log_handle = getattr(handle, "log_handle", None)
        if log_handle is None:
            return
        handle.log_handle = None
        try:
            log_handle.close()
        except Exception:  # noqa: BLE001 - cleanup must never raise
            pass

    def _runtime_dir(self, profile_id: str) -> Path:
        """Resolve a per-profile runtime dir without escaping ``data_root``."""
        try:
            return resolve_within(self.data_root / "runtime", require_id(profile_id, "档案 ID"))
        except ValueError as exc:
            raise MihomoError(str(exc)) from exc

    def _speedtest_dir(self) -> Path:
        """Runtime dir for the throwaway core used by latency tests.

        Kept separate from :meth:`_runtime_dir` on purpose. That one resolves a
        *profile* directory and validates the name as a profile ID, which the
        speed test has no reason to satisfy - it is a global, temporary core,
        not one profile's. Folding it in there made ``require_id`` reject
        ``__speedtest__`` and the whole test-nodes call returned a 500.

        The name is a module constant, so it cannot carry user input; the
        backstop still runs to keep every runtime path built the same way.
        """
        try:
            return resolve_within(self.data_root / "runtime", self.SPEEDTEST_ID)
        except ValueError as exc:  # pragma: no cover - constant cannot escape
            raise MihomoError(str(exc)) from exc

    def stop_all(self) -> None:
        with self._lock:
            profile_ids = list(self._handles)
        for profile_id in profile_ids:
            self.stop(profile_id)

    def sweep_orphans(self) -> int:
        """Kill mihomo processes left behind by a force-killed previous run.

        Safe to call at startup: the single-instance lock guarantees no other
        ZenCloak is running, so any live mihomo whose PID file sits in our
        runtime dir is an orphan. The PID is verified against the process
        image path before killing, so PID reuse cannot hurt an unrelated
        process.
        """
        killed = 0
        runtime_root = self.data_root / "runtime"
        if not runtime_root.is_dir():
            return 0
        for work_dir in runtime_root.iterdir():
            pid_file = work_dir / MIHOMO_PID_FILE
            if not pid_file.is_file():
                continue
            try:
                pid = int(pid_file.read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                pid_file.unlink(missing_ok=True)
                continue
            if _terminate_mihomo_pid(pid):
                killed += 1
            pid_file.unlink(missing_ok=True)
        return killed

    def status(self, profile_id: str) -> dict[str, Any]:
        with self._lock:
            handle = self._handles.get(profile_id)
        if handle is None:
            return {"profile_id": profile_id, "status": "stopped"}
        return {
            "profile_id": profile_id,
            "status": handle.status,
            "node": handle.node,
            "mixed_port": handle.mixed_port,
            "controller_port": handle.controller_port,
            "error": handle.error,
            "started_at": handle.started_at,
        }

    def load_nodes(self, sub_id: str) -> list[dict[str, Any]]:
        return load_nodes(self.data_root, sub_id)

    def _controller_request(
        self,
        handle: ProxyHandle,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> Any:
        url = f"http://127.0.0.1:{handle.controller_port}{path}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {handle.secret}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.status == 204:
                return None
            return json.loads(response.read().decode("utf-8"))

    def _wait_ready(self, handle: ProxyHandle, timeout: float = 10.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if handle.process and handle.process.poll() is not None:
                raise MihomoError(
                    f"mihomo 进程提前退出，code={handle.process.returncode}"
                )
            try:
                self._controller_request(handle, "GET", "/version")
                return
            except Exception:
                time.sleep(0.2)
        raise MihomoError("mihomo 控制器启动超时")

    def _select_node(self, handle: ProxyHandle, node_name: str) -> None:
        self._controller_request(
            handle,
            "PUT",
            "/proxies/GLOBAL",
            {"name": node_name},
        )

    def probe_handle_node(
        self,
        handle: ProxyHandle,
        node_name: str,
        *,
        url: str = "http://www.gstatic.com/generate_204",
        timeout_ms: int = 4000,
    ) -> int | None:
        """Probe one node on an already-running mihomo handle; return delay_ms or None."""
        path = (
            f"/proxies/{urllib.parse.quote(node_name, safe='')}/delay"
            f"?url={urllib.parse.quote(url, safe=':/?=&')}&timeout={timeout_ms}"
        )
        try:
            data = self._controller_request(handle, "GET", path)
            delay = data.get("delay") if isinstance(data, dict) else None
            return int(delay) if delay and int(delay) > 0 else None
        except Exception:  # noqa: BLE001
            return None

    def ensure_healthy_node(
        self,
        handle: ProxyHandle,
        nodes: list[dict[str, Any]],
        preferred_node: str | None,
        *,
        region_hint: str | None = None,
        timeout_ms: int = 4000,
    ) -> dict[str, Any]:
        """Verify ``preferred_node`` is reachable; if not, fail over to the fastest healthy backup."""
        active = preferred_node or handle.node or (str(nodes[0]["name"]) if nodes else "")
        if not active:
            raise MihomoError("订阅中没有可用节点")
        delay = self.probe_handle_node(handle, active, timeout_ms=timeout_ms)
        if delay is not None:
            return {"failed_over": False, "node": active, "delay_ms": delay}

        target_region = (region_hint or "").strip() or infer_region(active)
        same_region: list[str] = []
        others: list[str] = []
        for n in nodes:
            name = str(n.get("name") or "")
            if not name or name == active:
                continue
            if target_region and target_region != "其他" and infer_region(name) == target_region:
                same_region.append(name)
            else:
                others.append(name)
        candidates = (same_region + others)[:12]
        if not candidates:
            raise MihomoError(f"代理节点 {active} 不可达且无备用节点，已阻止启动")

        def _probe(name: str) -> tuple[str, int | None]:
            return (name, self.probe_handle_node(handle, name, timeout_ms=timeout_ms))

        with ThreadPoolExecutor(max_workers=min(8, len(candidates))) as pool:
            results = list(pool.map(_probe, candidates))

        # Prefer fastest same-region healthy node, else fastest healthy overall
        same_set = set(same_region)
        healthy_same = [(n, d) for n, d in results if d is not None and n in same_set]
        healthy_any = [(n, d) for n, d in results if d is not None]
        chosen_pool = healthy_same or healthy_any
        if not chosen_pool:
            raise MihomoError(f"代理节点 {active} 及 {len(candidates)} 个备用节点均不可达，已阻止启动")

        best_name, best_delay = min(chosen_pool, key=lambda pair: pair[1])
        self._select_node(handle, best_name)
        handle.node = best_name
        return {
            "failed_over": True,
            "from": active,
            "to": best_name,
            "delay_ms": best_delay,
        }

    def detect_exit_ip(self, profile_id: str, timeout: float = 15.0) -> str:
        with self._lock:
            handle = self._handles.get(profile_id)
        if handle is None or handle.status != "running":
            raise MihomoError("代理未运行")
        proxy_handler = urllib.request.ProxyHandler(
            {
                "http": f"http://127.0.0.1:{handle.mixed_port}",
                "https": f"http://127.0.0.1:{handle.mixed_port}",
            }
        )
        opener = urllib.request.build_opener(proxy_handler)
        with opener.open("http://api.ipify.org", timeout=timeout) as response:
            return response.read().decode("utf-8").strip()

    SPEEDTEST_ID = "__speedtest__"

    def test_nodes(
        self,
        nodes: list[dict[str, Any]],
        url: str = "http://www.gstatic.com/generate_204",
        timeout_ms: int = 5000,
        workers: int = 16,
    ) -> list[dict[str, Any]]:
        """Measure real proxy latency for nodes via a temporary mihomo core.

        Uses the controller's ``/proxies/{name}/delay`` endpoint — the same
        mechanism Clash-family clients use — so the number reflects a full
        HTTP round trip through the proxy, not a local TCP handshake.
        """
        if not nodes:
            return []
        run_id = f"{self.SPEEDTEST_ID}_{secrets.token_hex(4)}"
        handle = self.start(run_id, nodes)
        try:
            def probe(node: dict[str, Any]) -> dict[str, Any]:
                name = str(node.get("name"))
                path = (
                    f"/proxies/{urllib.parse.quote(name, safe='')}/delay"
                    f"?url={urllib.parse.quote(url, safe=':/?=&')}&timeout={timeout_ms}"
                )
                try:
                    data = self._controller_request(handle, "GET", path)
                    return {"node": name, "delay_ms": data.get("delay"), "error": None}
                except Exception as exc:  # noqa: BLE001 - per-node failures are data
                    return {"node": name, "delay_ms": None, "error": str(exc)}

            with ThreadPoolExecutor(max_workers=min(workers, max(1, len(nodes)))) as pool:
                return list(pool.map(probe, nodes))
        finally:
            self.stop(run_id)
            shutil.rmtree(self._speedtest_dir() / run_id, ignore_errors=True)

    @staticmethod
    def _parse_traffic_line(line: str) -> dict[str, str] | None:
        if " --> " not in line or " using " not in line:
            return None
        proto = "UDP" if "[UDP]" in line else "TCP"
        _, _, after_arrow = line.partition(" --> ")
        target, _, after_match = after_arrow.partition(" match ")
        if not target:
            target, _, after_match = after_arrow.partition(" using ")
            rule_part = ""
        else:
            rule_part, _, after_using = after_match.partition(" using ")
            after_match = after_using
        outbound = after_match.strip().strip('"')
        clean_target = target.strip().strip('"')
        if not clean_target or not outbound:
            return None
        time_val = ""
        if 'time="' in line:
            _, _, rest = line.partition('time="')
            time_val = rest.split('"', 1)[0]
        return {
            "time": time_val,
            "proto": proto,
            "target": clean_target,
            "rule": rule_part.strip(),
            "outbound": outbound,
        }

    def recent_traffic(self, profile_id: str, limit: int = 80) -> list[dict[str, str]]:
        """Return recent outbound connection entries from the tail of mihomo.log."""
        runtime_dir = self._runtime_dir(profile_id)
        log_path = runtime_dir / "mihomo.log"
        if not log_path.exists():
            return []
        try:
            max_tail_bytes = 256 * 1024
            with log_path.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - max_tail_bytes))
                raw = fh.read()
            lines = raw.decode("utf-8", errors="replace").splitlines()
        except OSError:
            return []
        entries: list[dict[str, str]] = []
        for raw_line in reversed(lines[-500:]):
            parsed = self._parse_traffic_line(raw_line)
            if parsed is not None:
                entries.append(parsed)
                if len(entries) >= limit:
                    break
        return entries
