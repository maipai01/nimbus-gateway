"""Find the Nimbus server (MQTT 1883 + backend 8000) on whatever network the Pi is on.

Used when the configured server is unreachable, e.g. at the demo the Pi and the laptop both join a
phone hotspot and the laptop gets a new IP. Order: configured host -> extra candidates -> scan the /24
of every local IPv4 interface for port 1883, confirmed by GET http://<ip>:8000/api/health.
"""
import ipaddress
import logging
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor

import requests

log = logging.getLogger("discovery")


def _port_open(ip: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def is_nimbus(ip: str, mqtt_port: int = 1883, api_port: int = 8000) -> bool:
    if not _port_open(ip, mqtt_port, 1.0):
        return False
    try:
        r = requests.get(f"http://{ip}:{api_port}/api/health", timeout=2)
        return r.status_code == 200 and r.json().get("ok") is True
    except (requests.RequestException, ValueError):
        return False


def _local_networks() -> list[ipaddress.IPv4Network]:
    nets = []
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"], capture_output=True,
                             text=True, timeout=3).stdout
        for line in out.splitlines():
            cidr = line.split()[3]
            iface = ipaddress.IPv4Interface(cidr)
            nets.append(ipaddress.IPv4Network(f"{iface.ip}/24", strict=False))  # cap scan size at /24
    except Exception as e:
        log.warning("cannot list interfaces: %s", e)
    return nets


def find_server(candidates: list[str], mqtt_port: int = 1883, api_port: int = 8000) -> str | None:
    for host in candidates:
        if host and is_nimbus(host, mqtt_port, api_port):
            return host
    own = {str(ip) for ip in _own_ips()}
    for net in _local_networks():
        hosts = [str(h) for h in net.hosts() if str(h) not in own]
        log.info("scanning %s for a Nimbus server ...", net)
        with ThreadPoolExecutor(max_workers=64) as ex:
            open_hosts = [h for h, ok in zip(hosts, ex.map(lambda h: _port_open(h, mqtt_port), hosts)) if ok]
        for h in open_hosts:
            if is_nimbus(h, mqtt_port, api_port):
                return h
    return None


def _own_ips():
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout
        return out.split()
    except Exception:
        return []
