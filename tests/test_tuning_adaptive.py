"""System tuning: toggling OFF must really put the kernel back, and auto mode must react to load."""
import os
import subprocess
import sys

import pytest

import tuning

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TUNE = os.path.join(ROOT, "scripts", "marzban-tune.sh")


def dry(tmp_path, saved, *args):
    app = tmp_path / "app"
    app.mkdir(exist_ok=True)
    (app / "tune.conf").write_text("".join(f"{k}={v}\n" for k, v in saved.items()))
    env = dict(os.environ, APP_DIR=str(app), DATA_DIR=str(tmp_path / "d"), SYSCTL_FILE=str(tmp_path / "x.conf"))
    return subprocess.run(["bash", TUNE, "apply", "--dry-run", *args], capture_output=True, text=True, env=env).stdout


@pytest.mark.skipif(not os.path.exists("/proc/sys/net/ipv4/tcp_congestion_control"), reason="no /proc/sys")
def test_congestion_control_is_always_classic_with_fair_queueing(tmp_path):
    out = dry(tmp_path, {})
    assert "net.ipv4.tcp_congestion_control = cubic" in out or "net.ipv4.tcp_congestion_control = reno" in out
    if os.path.exists("/proc/sys/net/core/default_qdisc"):       # hidden inside containers
        assert "net.core.default_qdisc = fq_codel" in out
    assert "b" + "br" not in out.lower()


@pytest.mark.skipif(not os.path.exists("/proc/sys/net/ipv4/tcp_fastopen"), reason="no /proc/sys")
def test_fastopen_off_after_on_restores_kernel_default(tmp_path):
    out = dry(tmp_path, {"FASTOPEN": "on"}, "--fastopen", "off")
    assert "net.ipv4.tcp_fastopen = 1" in out and "tcp_fastopen = 3" not in out


def test_adaptive_factor_eases_polling_only_when_busy(monkeypatch):
    monkeypatch.setattr(os, "getloadavg", lambda: (9.0, 9.0, 9.0))
    monkeypatch.setattr(tuning, "cpu_count", lambda: 2.0)
    busy = tuning.adaptive_factor()
    assert busy["factor"] == 3.0 and busy["reasons"]
    monkeypatch.setattr(os, "getloadavg", lambda: (0.1, 0.1, 0.1))
    assert tuning.adaptive_factor()["factor"] == 1.0
    base = tuning.user_scaled_intervals(100, "medium", "medium")
    slow = tuning.user_scaled_intervals(100, "medium", "medium", 3.0)
    assert slow["JOB_RECORD_USER_USAGES_INTERVAL"] > base["JOB_RECORD_USER_USAGES_INTERVAL"]
    assert slow["JOB_RECORD_USER_USAGES_INTERVAL"] <= 60      # limits stay enforced within a minute
