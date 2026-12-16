#!/usr/bin/env python3
"""Interactive setup wizard for Deck.

Discovers Nest Hub / Google Cast devices on the local network, detects this Mac's
LAN IP address for the Cast Receiver URL, and writes:
  ~/Library/Application Support/Deck/config.json
"""
import json
import socket
import sys
from pathlib import Path

import pychromecast

STATE_DIR = Path.home() / "Library" / "Application Support" / "Deck"
CONFIG_PATH = STATE_DIR / "config.json"


def detect_lan_ip(target_host: str = "8.8.8.8") -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_host, 8009))
        return s.getsockname()[0]
    except OSError:
        return "192.168.1.50"
    finally:
        s.close()


def discover_hubs(timeout: int = 6) -> list[dict]:
    print(f"Scanning your Wi-Fi for Google Cast / Nest Hub devices ({timeout}s)...")
    casts, browser = pychromecast.get_chromecasts(timeout=timeout)
    try:
        found = []
        for c in casts:
            info = c.cast_info
            found.append({
                "name": info.friendly_name,
                "model": info.model_name,
                "host": info.host,
                "uuid": str(info.uuid),
            })
        return sorted(found, key=lambda d: d["name"].lower())
    finally:
        browser.stop_discovery()


def prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        raw = input(f"{label}{suffix}: ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nSetup cancelled.")
        sys.exit(1)
    return raw or default


def main() -> None:
    print("\n=== Deck Setup ===\n")
    existing = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}

    hubs = discover_hubs()
    selected = None
    if hubs:
        print("\nFound Cast devices:")
        for idx, h in enumerate(hubs, 1):
            print(f"  {idx}. {h['name']} ({h['model']}) — {h['host']}  [{h['uuid']}]")
        choice = prompt("\nPick a device number (or press Enter for manual entry)", "1")
        if choice.isdigit() and 1 <= int(choice) <= len(hubs):
            selected = hubs[int(choice) - 1]
    else:
        print("\nNo Cast devices found automatically. You can enter your Nest Hub details manually.")

    prev_hub = existing.get("hub") or {}
    hub_name = selected["name"] if selected else prompt("Nest Hub friendly name", prev_hub.get("name", "Office Display"))
    hub_host = selected["host"] if selected else prompt("Nest Hub IP address", prev_hub.get("host", "192.168.1.100"))
    hub_uuid = selected["uuid"] if selected else prompt("Nest Hub Cast UUID", prev_hub.get("uuid", ""))

    lan_ip = detect_lan_ip(hub_host)
    default_url = existing.get("receiver_url") or f"http://{lan_ip}:8766/"
    print(f"\nThis Mac's current LAN IP is: {lan_ip}")
    print(f"In the Google Cast Developer Console (https://cast.google.com/publish), set your")
    print(f"Custom Receiver URL to:  http://{lan_ip}:8766/")
    print("(Tip: Reserve this IP for your Mac in your router's DHCP settings so it never changes.)\n")

    receiver_url = prompt("Receiver URL", default_url)
    app_id = prompt("Google Cast Application ID (8 characters from Cast Console)", existing.get("app_id", "")).upper()

    print("\nOptional: only run Deck while a specific external monitor is plugged in.")
    print("Leave blank to keep Deck active whenever this Mac is awake.")
    desk_display = prompt("Desk display name match (e.g. LG, Studio Display, or blank)", existing.get("desk_display", ""))

    config = {
        "app_id": app_id,
        "receiver_url": receiver_url,
        "hub": {
            "name": hub_name,
            "host": hub_host,
            "uuid": hub_uuid,
        },
        "editor_port": int(existing.get("editor_port", 8767)),
        "desk_display": desk_display,
        "refresh_seconds": int(existing.get("refresh_seconds", 5)),
        "meet_detect": existing.get("meet_detect", None),
    }

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, indent=2) + "\n")
    print(f"\nSaved configuration to:\n  {CONFIG_PATH}")
    print("\nNext steps:")
    print("  1. Make sure your Nest Hub is registered as a Test Device in the Cast Console and rebooted.")
    print("  2. Open /Applications/Deck.app (or click the grid icon in your menu bar).")


if __name__ == "__main__":
    main()
