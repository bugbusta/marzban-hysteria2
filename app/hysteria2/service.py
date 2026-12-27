"""Lifecycle management of the ``hysteria`` server processes.

Hysteria 2 is *not* an Xray inbound: Marzban supervises it as separate subprocesses, renders the official YAML config from
the validated settings, and talks to them only through the documented Traffic Stats API.

One process ("instance") runs per server UDP port: hosts that share a port are served by one instance (see
``hosts.groups``), hosts on different ports get their own. Instances whose rendered config did not change are left
alone when settings are applied, so other clients stay connected. Hysteria ignores SIGHUP (verified on v2.13.0), so
"reload" is a controlled, validated restart of the instances that changed, with automatic rollback.
"""
import json
import logging
import os
import re
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections import deque
from datetime import datetime
from typing import Deque, Dict, List, Optional, Tuple

import requests
import yaml

from config import HYSTERIA2_BLOCK_PRIVATE, HYSTERIA2_EXECUTABLE_PATH

from . import INTEGRATION_VERSION, certs, hosts as hostmod, procnet, store
from .auth_server import auth_server
from .render import listen_address, render_config
from .schema import AuthMode, Hysteria2Settings, TLSMode
from .users import cache

log = logging.getLogger("uvicorn.error")

STOP_TIMEOUT = 10
HUNG_AFTER = 3   # consecutive unanswered health checks before a live process counts as frozen
START_TIMEOUT_DEFAULT = 20
START_TIMEOUT_ACME = 60
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
ACME_HINTS = ("acme", "certificate obtained", "certificate renew", "obtain", "renew", "solving challenge")

# VPN clients must not reach services of the server itself (panel, Xray API, database) or of its private network.
# Xray does the same with its geoip:private rule; without this list Hysteria would connect a client anywhere.
PRIVATE_NETWORKS = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
                    "192.168.0.0/16", "::/127", "fc00::/7", "fe80::/10")

Plan = Dict[int, Tuple[list, Hysteria2Settings]]


class Hysteria2Error(Exception):
    """Operation failed; message is safe to show to the admin."""


class ConfigRejected(Hysteria2Error):
    """The hysteria binary (or schema) refused the configuration; nothing was applied."""


def _free_port(kind: int = socket.SOCK_DGRAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Instance:
    """One supervised hysteria process, identified by its server UDP port."""

    def __init__(self, svc: "Hysteria2Service", port: int):
        self.svc = svc
        self.port = port
        self.proc: Optional[subprocess.Popen] = None
        self.started_at: Optional[float] = None
        self.logs: Deque[str] = deque(maxlen=300)
        self.stats_port: Optional[int] = None
        self.signature: Optional[str] = None      # rendered config without the per-start stats port
        self.manual_stop = False
        self.failures = 0
        self.next_retry = 0.0
        self.unanswered = 0

    # ---- paths
    @property
    def dir(self) -> str:
        d = os.path.join(store.data_dir(), "instances", str(self.port))
        os.makedirs(d, mode=0o700, exist_ok=True)
        return d

    @property
    def config_path(self) -> str:
        return os.path.join(self.dir, "config.yaml")

    @property
    def pid_path(self) -> str:
        return os.path.join(self.dir, "hysteria.pid")

    @property
    def acme_dir(self) -> str:
        return os.path.join(self.dir, "acme")

    # ---- process helpers
    def exit_reason(self) -> str:
        """Why the process we started is gone, in a few words (no secrets: hysteria's log never contains them at error level)."""
        code = self.proc.poll() if self.proc else None
        if code == -9:
            return "killed (signal 9), usually by the system because memory ran out"
        if code is not None and code < 0:
            return f"ended by signal {-code}"
        last = next((x for x in reversed(self.logs) if "FATAL" in x or "ERROR" in x or "panic" in x), "")
        return (f"exit code {code}" if code is not None else "not running") + (f": {last.strip()[:160]}" if last else "")

    def _read_pidfile(self) -> Optional[Dict]:
        try:
            with open(self.pid_path) as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def _verify_pid(self, info: Optional[Dict]) -> bool:
        """A PID is ours only if start time, binary and config path all match (PID reuse safe)."""
        if not info:
            return False
        pid = info.get("pid")
        if not isinstance(pid, int) or procnet.start_ticks(pid) != info.get("start_ticks"):
            return False
        args = procnet.cmdline(pid)
        return bool(args) and os.path.realpath(args[0]) == os.path.realpath(self.svc.binary) and self.config_path in args

    def pid(self) -> Optional[int]:
        if self.proc and self.proc.poll() is None:
            return self.proc.pid
        info = self._read_pidfile()
        return info["pid"] if self._verify_pid(info) else None

    def is_running(self) -> bool:
        return self.pid() is not None

    def _terminate_pid(self, pid: int):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.time() + STOP_TIMEOUT
        while time.time() < deadline:
            if procnet.start_ticks(pid) is None:
                return
            if self.proc and self.proc.pid == pid and self.proc.poll() is not None:
                return
            time.sleep(0.2)
        log.warning("hysteria2[%s]: pid %s ignored SIGTERM for %ss, sending SIGKILL", self.port, pid, STOP_TIMEOUT)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def _pump_logs(self, proc: subprocess.Popen):
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = ANSI_RE.sub("", raw.rstrip("\n"))
            self.logs.append(f"{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} [{self.port}] {line}")
            lower = line.lower()
            if any(h in lower for h in ACME_HINTS):
                try:
                    store.update_state(last_acme_event={"at": datetime.utcnow().isoformat() + "Z", "port": self.port,
                                                        "message": line[:500], "line": line[:500]})
                except Exception:
                    pass
            if "FATAL" in line or "ERROR" in line:
                log.error("hysteria2[%s]: %s", self.port, line)

    # ---- lifecycle
    def stop(self):
        pids = set()
        if self.proc and self.proc.poll() is None:
            pids.add(self.proc.pid)
        info = self._read_pidfile()
        if self._verify_pid(info):
            pids.add(info["pid"])
        if pids and self.stats_port:
            from . import stats           # local import: stats -> service
            stats.collect(self)
        for pid in pids:
            self._terminate_pid(pid)
        if self.proc:
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        self.proc, self.started_at, self.signature = None, None, None
        try:
            os.unlink(self.pid_path)
        except FileNotFoundError:
            pass

    def start(self, eff: Hysteria2Settings):
        svc = self.svc
        if not (os.path.isfile(svc.binary) and os.access(svc.binary, os.X_OK)):
            raise Hysteria2Error(f"hysteria binary not found or not executable at {svc.binary}")
        auth_server.start()
        self.stop()
        self.stats_port = _free_port(socket.SOCK_STREAM)
        cfg = svc.render(eff, self)
        self.signature = svc.signature(cfg)
        store.atomic_write(self.config_path, yaml.safe_dump(cfg, sort_keys=False), 0o600)
        os.makedirs(self.acme_dir, mode=0o700, exist_ok=True)
        proc = subprocess.Popen(
            [svc.binary, "server", "-c", self.config_path, "--disable-update-check", "-l", eff.log.level],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, start_new_session=True,
        )
        self.proc, self.started_at, self.manual_stop = proc, time.time(), False
        self.unanswered = 0
        store.atomic_write(self.pid_path, json.dumps({"pid": proc.pid, "start_ticks": procnet.start_ticks(proc.pid),
                                                      "binary": svc.binary, "config": self.config_path}))
        threading.Thread(target=self._pump_logs, args=(proc,), name=f"hy2-log-{self.port}", daemon=True).start()
        timeout = START_TIMEOUT_ACME if eff.tls.mode == TLSMode.acme else START_TIMEOUT_DEFAULT
        self._wait_healthy(proc, timeout)

    def _wait_healthy(self, proc: subprocess.Popen, timeout: float):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                time.sleep(0.2)  # let the log pump flush the FATAL line
                tail = "; ".join(list(self.logs)[-3:])
                raise Hysteria2Error(f"hysteria (UDP {self.port}) exited with code {proc.returncode}: {tail}")
            if self._udp_bound(proc.pid) and self.stats_reachable():
                return
            time.sleep(0.3)
        raise Hysteria2Error(f"hysteria did not start listening on UDP {self.port} within {int(timeout)}s")

    def _udp_bound(self, pid: int) -> bool:
        owned = procnet.socket_inodes_of(pid)
        return any(p == self.port and inode in owned for _, p, inode in procnet.listeners("udp"))

    # ---- Traffic Stats API
    def stats(self, method: str, path: str, **kwargs):
        if not self.stats_port:
            raise Hysteria2Error("stats port unknown (instance was not started by this panel session)")
        url = f"http://127.0.0.1:{self.stats_port}{path}"
        headers = {"Authorization": store.secrets_store()["stats_secret"]}
        resp = requests.request(method, url, headers=headers, timeout=3, **kwargs)
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def responds(self, tries: int = 3) -> bool:
        """One slow answer on a busy server must not restart (and disconnect) everybody."""
        for attempt in range(tries):
            if self.stats_reachable():
                return True
            if attempt + 1 < tries:
                time.sleep(1)
        return False

    def is_hung(self) -> bool:
        """Alive but not answering on several checks in a row."""
        if self.stats_reachable():
            self.unanswered = 0
            return False
        self.unanswered += 1
        return self.unanswered >= HUNG_AFTER

    def stats_reachable(self) -> bool:
        try:
            self.stats("GET", "/online")
            return True
        except (requests.RequestException, ValueError, Hysteria2Error):
            return False


class Hysteria2Service:
    def __init__(self):
        self._lock = threading.RLock()
        self.instances: Dict[int, Instance] = {}
        self._caps: Dict[str, bool] = {}
        self._caps_key = None
        self._version: Optional[str] = None

    # ---- paths -------------------------------------------------------------------------
    @property
    def binary(self) -> str:
        return HYSTERIA2_EXECUTABLE_PATH

    def path(self, *parts: str) -> str:
        return os.path.join(store.data_dir(), *parts)

    @property
    def config_path(self) -> str:
        """Config file of the first instance (kept for scripts and tests that expect a single server)."""
        plan = hostmod.plan(store.load_settings())
        port = next(iter(plan), None) or next(iter(self.instances), 8443)
        return os.path.join(store.data_dir(), "instances", str(port), "config.yaml")

    # ---- binary ------------------------------------------------------------------------
    def binary_info(self) -> Dict:
        info = {"path": self.binary, "installed": False, "version": None, "capabilities": {}}
        if not (os.path.isfile(self.binary) and os.access(self.binary, os.X_OK)):
            return info
        info["installed"] = True
        try:
            key = (self.binary, os.stat(self.binary).st_mtime_ns)
        except OSError:
            key = (self.binary, 0)
        if self._caps_key != key:   # starting the binary is slow: do it once per installed file, not on every status call
            try:
                out = subprocess.run([self.binary, "version"], capture_output=True, text=True, timeout=10).stdout
                m = re.search(r"Version:\s*(\S+)", out)
                self._version = m.group(1) if m else None
            except (OSError, subprocess.SubprocessError):
                self._version = None
            self._caps, self._caps_key = self.capabilities(), key
        info["version"] = self._version
        info["capabilities"] = dict(self._caps)
        return info

    def capabilities(self) -> Dict[str, bool]:
        """Probe the installed binary instead of trusting docs: unsupported options stay hidden."""
        caps = {"salamander": True, "gecko": False, "ech_command": False}
        try:
            helptxt = subprocess.run([self.binary, "--help"], capture_output=True, text=True, timeout=10)
            caps["ech_command"] = " ech " in helptxt.stdout
        except (OSError, subprocess.SubprocessError):
            return caps
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cert, key = self._make_throwaway_cert(tmp)
                cfg = {
                    "listen": f"127.0.0.1:{_free_port()}",
                    "tls": {"cert": cert, "key": key},
                    "auth": {"type": "password", "password": "capability-probe"},
                    "obfs": {"type": "gecko", "gecko": {"password": "capabilityprobe"}},
                }
                caps["gecko"] = self._trial_run(cfg, tmp) is None
        except Exception:  # probing must never break status
            pass
        return caps

    # ---- config ------------------------------------------------------------------------
    def render(self, eff: Hysteria2Settings, inst: Optional[Instance] = None,
               stats_port: Optional[int] = None, acme_dir: Optional[str] = None) -> dict:
        sec = store.secrets_store()
        userpass = None
        if eff.auth_mode == AuthMode.userpass:
            userpass = {acc.identity: acc.secret for acc in cache.all().values() if acc.allowed()}
        port = stats_port or (inst.stats_port if inst else None) or 18444
        cfg = render_config(
            eff,
            auth_url=auth_server.url(),
            stats_listen=f"127.0.0.1:{port}",
            stats_secret=sec["stats_secret"],
            acme_dir=acme_dir or (inst.acme_dir if inst else hostmod.acme_dir(eff.network.udp_port)),
            userpass=userpass,
        )
        if HYSTERIA2_BLOCK_PRIVATE:
            cfg["acl"] = {"inline": [f"reject({net})" for net in PRIVATE_NETWORKS] + ["direct(all)"]}
        return cfg

    @staticmethod
    def signature(cfg: dict) -> str:
        c = json.loads(json.dumps(cfg))
        c.pop("trafficStats", None)
        return json.dumps(c, sort_keys=True)

    def build_configs(self, settings: Hysteria2Settings) -> Dict[int, dict]:
        """Rendered config of every instance that would run (placeholder stats port: for previews and validation)."""
        return {port: self.render(eff, stats_port=18444) for port, (_g, eff) in hostmod.plan(settings).items()}

    def _make_throwaway_cert(self, directory: str):
        cert, key = os.path.join(directory, "t.crt"), os.path.join(directory, "t.key")
        subprocess.run([self.binary, "cert", "--host", "localhost", "--cert", cert, "--key", key,
                        "--overwrite"], capture_output=True, timeout=20, check=True)
        return cert, key

    def _trial_run(self, cfg: dict, workdir: str, seconds: float = 1.5) -> Optional[str]:
        """Run the real binary on loopback; return the FATAL reason if it refuses the config."""
        path = os.path.join(workdir, "trial.yaml")
        with open(path, "w") as f:
            yaml.safe_dump(cfg, f)
        proc = subprocess.Popen([self.binary, "server", "-c", path, "--disable-update-check",
                                 "--log-format", "json"], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        try:
            proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            return None
        out = proc.stdout.read() if proc.stdout else ""
        for line in reversed(out.splitlines()):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("level") == "fatal" or "error" in rec:
                return str(rec.get("error") or rec.get("msg"))
        return out.strip()[-300:] or "hysteria exited immediately"

    def _validate_instance(self, port: int, eff: Hysteria2Settings) -> None:
        cfg = self.render(eff, stats_port=18444, acme_dir="/tmp/acme-trial")
        with tempfile.TemporaryDirectory() as tmp:
            # Everything that would touch the real network / ACME is swapped for loopback stand-ins.
            cert, key = self._make_throwaway_cert(tmp)
            cfg = json.loads(json.dumps(cfg))
            cfg["listen"] = f"127.0.0.1:{_free_port()}"
            cfg.pop("acme", None)
            cfg["tls"] = {"cert": cert, "key": key}
            cfg["trafficStats"] = {"listen": f"127.0.0.1:{_free_port(socket.SOCK_STREAM)}", "secret": "trial"}
            if "masquerade" in cfg:
                cfg["masquerade"].pop("listenHTTP", None)
                cfg["masquerade"].pop("listenHTTPS", None)
                cfg["masquerade"].pop("forceHTTPS", None)
            err = self._trial_run(cfg, tmp)
        if err:
            raise ConfigRejected(f"UDP {port}: {err}")

    def validate(self, settings: Hysteria2Settings) -> None:
        """Ask the actual binary to parse every rendered instance config (schema already validated)."""
        plan = hostmod.plan(settings)
        if not plan:
            return
        if not (os.path.isfile(self.binary) and os.access(self.binary, os.X_OK)):
            raise ConfigRejected(f"hysteria binary not found or not executable at {self.binary}")
        for port, (_g, eff) in plan.items():
            self._validate_instance(port, eff)

    # ---- status of processes -------------------------------------------------------------
    def pid(self) -> Optional[int]:
        with self._lock:
            for inst in self.instances.values():
                p = inst.pid()
                if p:
                    return p
        return None

    def is_running(self) -> bool:
        with self._lock:
            return any(i.is_running() for i in self.instances.values())

    def running_instances(self) -> List[Instance]:
        with self._lock:
            return [i for i in self.instances.values() if i.is_running()]

    def _adopt_instance(self, port: int) -> Instance:
        inst = self.instances.get(port)
        if inst is None:
            inst = self.instances[port] = Instance(self, port)
        return inst

    # ---- applying a plan -----------------------------------------------------------------
    def _sync_plan(self, plan: Plan, force: bool = False, only: Optional[set] = None) -> None:
        """Make the running processes match ``plan``: stop instances that are gone, (re)start new/changed ones.
        ``force`` restarts everything; ``only`` restricts which ports may be started (used by rollback)."""
        for port in list(self.instances):
            if port not in plan:
                self.instances[port].manual_stop = True
                self.instances[port].stop()
                del self.instances[port]
        for port, (_grp, eff) in plan.items():
            if only is not None and port not in only:
                continue
            inst = self._adopt_instance(port)
            wanted = self.signature(self.render(eff, stats_port=18444, acme_dir=inst.acme_dir))
            if not force and inst.is_running() and inst.signature == wanted and inst.responds():
                continue
            inst.start(eff)
            inst.failures = 0

    @staticmethod
    def _stability_migration(settings):
        """One-time (per installation): turn QUIC path-MTU discovery off. On mobile / NAT'd paths that probe is the classic cause of
        a tunnel that "freezes in the middle of use and wakes up when you ping or reconnect"; the cost is slightly smaller packets.
        Runs once (flag in the state store), so an operator who turns it back on in the settings keeps that choice."""
        try:
            if settings.enabled and not store.load_state().get("quic_stable_v1"):
                changed = not settings.quic.disable_path_mtu_discovery
                if changed:
                    settings.quic.disable_path_mtu_discovery = True
                    store.save_settings(settings)
                store.update_state(quic_stable_v1=True)
                return settings, changed
        except Exception as exc:                       # never block start-up over this
            log.warning("hysteria2: stability migration skipped: %s", exc)
        return settings, False

    def start(self):
        with self._lock:
            settings = store.load_settings()
            if not settings.enabled:
                raise Hysteria2Error("Hysteria 2 is disabled in settings")
            settings, _ = self._stability_migration(settings)
            self._sync_plan(hostmod.plan(settings))

    def stop(self):
        with self._lock:
            for inst in self.instances.values():
                inst.manual_stop = True
                inst.stop()

    def restart(self):
        """Validated restart of every instance (this is also what 'reload' means: hysteria has no hot reload)."""
        with self._lock:
            settings = store.load_settings()
            if not settings.enabled:
                raise Hysteria2Error("Hysteria 2 is disabled in settings")
            self.validate(settings)
            self._sync_plan(hostmod.plan(settings), force=True)

    def start_if_enabled(self):
        try:
            settings = store.load_settings()
            auth_server.start()
            if settings.enabled:
                self._heal_self_signed(settings)
                self.start()
        except Exception as exc:
            log.error("hysteria2: startup failed: %s", exc)
            store.update_state(last_error={"at": datetime.utcnow().isoformat() + "Z", "message": str(exc)})

    def _heal_self_signed(self, settings: Hysteria2Settings) -> None:
        """Self-signed certificate files gone (data directory replaced, restore without certs/, volume change):
        hysteria would crash-loop on "no such file". Issue a new one instead; the pin changes, so links change with it."""
        before = {h.id: h.pin_sha256 for h in settings.hosts}
        if hostmod.ensure_self_signed(settings, self.binary):
            store.save_settings(settings)
            moved = [h.id for h in settings.hosts if before.get(h.id) and before[h.id] != h.pin_sha256]
            if moved:
                log.warning("hysteria2: a self-signed certificate was missing and has been re-issued; its pin changed, "
                            "clients need the new link (hosts: %s)", ", ".join(moved))
            store.update_state(last_error=None)

    def shutdown(self):
        with self._lock:
            self.stop()
        auth_server.stop()
        try:                              # counters collected from the processes that were just stopped
            from . import stats
            stats.sync_stats()
        except Exception as exc:
            log.warning("hysteria2: final traffic sync failed: %s", exc)

    def apply(self, new: Hysteria2Settings) -> Dict:
        """Validate -> start/replace only the instances that changed -> health check -> save; roll back on any failure."""
        with self._lock:
            old = store.load_settings()
            old_plan = hostmod.plan(old)
            was_running = {p for p, i in self.instances.items() if i.is_running()}
            new_plan = hostmod.plan(new)
            if new_plan:
                self.validate(new)
            try:
                self._sync_plan(new_plan)
                store.save_settings(new)
                store.update_state(last_error=None, last_apply={"at": datetime.utcnow().isoformat() + "Z"})
            except Exception as exc:
                log.error("hysteria2: apply failed, rolling back: %s", exc)
                store.update_state(last_error={"at": datetime.utcnow().isoformat() + "Z",
                                               "message": str(exc), "rolled_back": True})
                try:
                    self._sync_plan(old_plan, force=True, only=was_running & set(old_plan))
                except Exception as exc2:  # rollback itself failed: say so loudly
                    log.error("hysteria2: rollback restart failed: %s", exc2)
                    raise Hysteria2Error(f"{exc} (rollback also failed: {exc2})") from exc
                raise Hysteria2Error(f"{exc} — previous configuration restored") from exc
            return self.status()

    def rewrite_userpass_if_needed(self):
        """Static-userpass mode only: re-render the user list and restart (no hot reload exists)."""
        with self._lock:
            settings = store.load_settings()
            if settings.enabled and settings.auth_mode == AuthMode.userpass:
                self.restart()

    # ---- supervision -------------------------------------------------------------------
    def watchdog(self):
        """Restart instances that died unexpectedly, with exponential backoff (5s .. 5min)."""
        with self._lock:
            settings = store.load_settings()
            if not getattr(self, "_migrated", False):
                self._migrated = True
                settings, changed = self._stability_migration(settings)
                if changed:                      # applied once: Hysteria restarts with the new QUIC setting
                    log.info("hysteria2: QUIC path-MTU discovery switched off (one-time stability setting)")
                    self._sync_plan(hostmod.plan(settings))
            plan = hostmod.plan(settings)
            for port in list(self.instances):
                if port not in plan:
                    self.instances[port].stop()
                    del self.instances[port]
            now = time.time()
            for port, (_grp, eff) in plan.items():
                inst = self._adopt_instance(port)
                if inst.manual_stop or now < inst.next_retry:
                    continue
                running = inst.is_running()
                if running and not inst.is_hung():
                    continue
                crashed = running or inst.started_at is not None
                if crashed:
                    cause = "not responding" if running else inst.exit_reason()
                    log.warning("hysteria2[%s]: process stopped (%s), attempting recovery", port, cause)
                else:                           # enabled/added a moment ago by another process: a first start, not a crash
                    log.info("hysteria2[%s]: starting (new in the settings)", port)
                try:
                    inst.start(eff)
                    inst.failures = 0
                    if not crashed:
                        continue
                    st = store.load_state()
                    entry = {"at": datetime.utcnow().isoformat() + "Z", "port": port, "cause": cause}
                    store.update_state(restarts=int(st.get("restarts", 0)) + 1, last_recovery=entry,
                                       recoveries=[*(st.get("recoveries") or []), entry][-50:])
                except Exception as exc:
                    inst.failures += 1
                    inst.next_retry = now + min(300, 5 * 2 ** inst.failures)
                    store.update_state(last_error={"at": datetime.utcnow().isoformat() + "Z", "message": str(exc)})
                    log.error("hysteria2[%s]: recovery failed (%s), next retry in %ds", port, exc,
                              int(inst.next_retry - now))

    # ---- Traffic Stats API (aggregated over instances) ----------------------------------
    def stats_reachable(self) -> bool:
        running = self.running_instances()
        return bool(running) and all(i.stats_reachable() for i in running)

    def fetch_traffic(self, clear: bool = True) -> Dict[str, Dict[str, int]]:
        total: Dict[str, Dict[str, int]] = {}
        errors, ok = [], 0
        for inst in self.running_instances():
            try:
                data = inst.stats("GET", "/traffic" + ("?clear=1" if clear else ""))
            except Exception as exc:
                errors.append(exc)
                log.warning("hysteria2[%s]: traffic fetch failed: %s", inst.port, exc)
                continue
            ok += 1
            for ident, c in (data or {}).items():
                t = total.setdefault(ident, {"tx": 0, "rx": 0})
                t["tx"] += int(c.get("tx", 0))
                t["rx"] += int(c.get("rx", 0))
        if errors and not ok:
            raise errors[0]
        return total

    def fetch_online(self) -> Dict[str, int]:
        online: Dict[str, int] = {}
        errors, ok = [], 0
        for inst in self.running_instances():
            try:
                data = inst.stats("GET", "/online")
            except Exception as exc:
                errors.append(exc)
                continue
            ok += 1
            for ident, n in (data or {}).items():
                online[ident] = online.get(ident, 0) + int(n)
        if errors and not ok:
            raise errors[0]
        return online

    def kick(self, identities: List[str]) -> None:
        if not identities:
            return
        errors, ok = [], 0
        for inst in self.running_instances():
            try:
                inst.stats("POST", "/kick", json=identities)
                ok += 1
            except Exception as exc:
                errors.append(exc)
        if errors and not ok:
            raise errors[0]

    # ---- status ------------------------------------------------------------------------
    def logs(self, limit: int = 200) -> List[str]:
        with self._lock:
            lines = [l for i in self.instances.values() for l in list(i.logs)]
        return sorted(lines)[-limit:]

    def instance_status(self, port: int, grp: list, eff: Hysteria2Settings) -> Dict:
        inst = self.instances.get(port)
        pid = inst.pid() if inst else None
        return {
            "port": port, "listen": listen_address(eff), "running": pid is not None, "pid": pid,
            "healthy": bool(pid) and bool(inst and inst.stats_reachable()),
            "uptime_seconds": int(time.time() - inst.started_at) if (pid and inst and inst.started_at) else None,
            "hosts": [h.id for h in grp], "tls_mode": eff.tls.mode.value, "tls": self._tls_health(port, eff),
        }

    def status(self) -> Dict:
        settings = store.load_settings()
        state = store.load_state()
        plan = hostmod.plan(settings)
        instances = [self.instance_status(p, g, e) for p, (g, e) in plan.items()]
        running = [i for i in instances if i["running"]]
        tls_bad = next((i["tls"] for i in instances if i["tls"].get("ready") is False), None)
        first = instances[0] if instances else None
        client = None
        if plan:
            from . import quick   # local import: quick -> diagnostics -> service
            try:
                client = quick.describe(next(iter(plan.values()))[1])
            except Exception:
                client = None
        return {
            "enabled": settings.enabled,
            "binary": self.binary_info(),
            "running": bool(running) or self.is_running(),
            "all_running": bool(instances) and len(running) == len(instances),
            "pid": first["pid"] if first else None,
            "uptime_seconds": max((i["uptime_seconds"] or 0 for i in running), default=None),
            "instances": instances,
            "hosts_total": len(settings.hosts),
            "hosts_active": len(hostmod.active(settings)),
            "listen": first["listen"] if first else "",
            "udp_port": int(first["port"]) if first else None,
            "tls_mode": first["tls_mode"] if first else None,
            "client": client,
            "auth_mode": settings.auth_mode.value,
            "accounts": cache.count(),
            "healthy": bool(instances) and all(i["healthy"] for i in instances),
            "auth_backend_running": auth_server.running,
            "last_stats": state.get("last_stats"),
            "last_sync": state.get("last_sync"),
            "last_error": state.get("last_error"),
            "last_apply": state.get("last_apply"),
            "last_recovery": state.get("last_recovery"),
            "last_cleanup": state.get("last_cleanup"),
            "restarts": state.get("restarts", 0),
            "tls": tls_bad or ({"ready": True, "problem": None} if instances else {"ready": None, "problem": None}),
            "integration": INTEGRATION_VERSION,
        }

    def _tls_health(self, port: int, eff: Hysteria2Settings) -> Dict:
        try:
            return certs.tls_health(eff, hostmod.acme_dir(port))
        except Exception as exc:  # status must never fail because of a diagnostic
            return {"mode": eff.tls.mode.value, "ready": None, "problem": f"could not inspect: {exc}", "warnings": []}


service = Hysteria2Service()
