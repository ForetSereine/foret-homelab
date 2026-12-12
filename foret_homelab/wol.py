"""Paquet magique Wake-on-LAN."""

from __future__ import annotations

import socket


def paquet_magique(mac: str) -> bytes:
    octets = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(octets) != 6:
        raise ValueError("adresse MAC invalide")
    return b"\xff" * 6 + octets * 16


def envoyer(mac: str, broadcast: str = "255.255.255.255", port: int = 9) -> int:
    paquet = paquet_magique(mac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        return s.sendto(paquet, (broadcast, port))
