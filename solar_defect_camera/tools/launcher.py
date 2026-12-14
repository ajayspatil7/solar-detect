"""One-command startup for the Solar Inspector demo.

Does everything an operator would otherwise have to do by hand: checks the API
key, starts the local analysis service, finds the camera on the network, and
opens the browser with the backend address already filled in.

Run it through "Start Solar Inspector.bat" (Windows) or
"Start Solar Inspector.command" (macOS) rather than directly.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.request
import webbrowser
from getpass import getpass
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from backend import camera as cam  # noqa: E402  (stdlib-only; safe before the venv check)
ENV_FILE = PROJECT / ".env.local"
PORT = 8000
PLACEHOLDER = "replace-with-your-openai-project-key"

RULE = "=" * 62

# Show progress as it happens rather than in one burst at the end.
try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass


def banner(text: str) -> None:
    print(f"\n{RULE}\n  {text}\n{RULE}")


def fail(text: str) -> None:
    print(f"\n  PROBLEM: {text}\n")


# --------------------------------------------------------------- API key ----
def read_env() -> dict[str, str]:
    settings: dict[str, str] = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                settings[key.strip()] = value.strip()
    return settings


def write_env(settings: dict[str, str]) -> None:
    body = "\n".join(f"{k}={v}" for k, v in settings.items()) + "\n"
    ENV_FILE.write_text(body, encoding="utf-8")
    try:
        ENV_FILE.chmod(0o600)  # no-op on Windows, meaningful elsewhere
    except OSError:
        pass


def ensure_api_key() -> bool:
    settings = read_env()
    key = settings.get("OPENAI_API_KEY", "")
    if key and key != PLACEHOLDER and len(key) > 20:
        print(f"  API key      : found ({len(key)} characters)")
        return True

    banner("FIRST-TIME SETUP")
    print("  This computer needs the OpenAI API key once. It is stored only in")
    print(f"  {ENV_FILE}")
    print("  and is never sent anywhere except OpenAI.\n")
    print("  Paste the key and press Enter. Nothing will appear on screen as")
    print("  you paste -- that is normal and means it is being hidden.\n")
    try:
        entered = getpass("  API key: ").strip()
    except (EOFError, KeyboardInterrupt):
        return False

    if not entered:
        fail("No key entered.")
        return False
    if not entered.startswith("sk-"):
        fail("That does not look like an OpenAI key -- they begin with 'sk-'.")
        return False

    settings.setdefault("OPENAI_MODEL", "gpt-5.6-luna")
    settings.setdefault("ANALYSIS_MODE", "openai")
    settings.setdefault("BACKEND_HOST", "0.0.0.0")
    settings.setdefault("BACKEND_PORT", str(PORT))
    settings["OPENAI_API_KEY"] = entered
    write_env(settings)
    print("\n  Key saved. You will not be asked again on this computer.")
    return True


# --------------------------------------------------------------- network ----
def lan_address() -> str | None:
    return cam.lan_address()


def find_camera(host_ip: str | None, remembered: str = "") -> str | None:
    return cam.discover(host_ip, remembered)


# ------------------------------------------------------- reach the camera --
# Words that mark a phone hotspot, which is where the camera usually is.
HOTSPOT_WORDS = ("iphone", "android", "galaxy", "pixel", "hotspot", "redmi",
                 "oneplus", "vivo", "oppo", "realme", "moto", "nokia")
MAX_NETWORK_TRIES = 4
BOOT_GRACE_S = 45  # a camera plugged in with the launcher needs ~30 s to join Wi-Fi
LOOK_MINUTES = 4


def windows_wifi():
    """The Windows Wi-Fi helpers, or None on any other system."""
    if sys.platform != "win32":
        return None
    import wifi_windows
    return wifi_windows


def current_ssid(wifi) -> str | None:
    try:
        connection = wifi.current_connection() if wifi else None
    except Exception:
        return None
    return connection.ssid if connection else None


def networks_to_try(networks, saved, current: str | None, remembered: str) -> list[str]:
    """Saved Wi-Fi networks worth switching to in search of the camera, most
    likely first: the one the camera was last found on, then phone hotspots,
    then the rest by signal. Networks the camera cannot join are skipped."""
    saved = set(saved)
    usable = [n for n in networks
              if n.ssid in saved and n.ssid != current and not n.is_enterprise
              and (n.has_2ghz or not n.channels)]
    usable.sort(key=lambda n: (n.ssid != remembered,
                               not any(w in n.ssid.lower() for w in HOTSPOT_WORDS),
                               -n.signal))
    names = [n.ssid for n in usable]
    # An iPhone can leave its hotspot out of the list yet still accept a join.
    if remembered and remembered in saved and remembered != current and remembered not in names:
        names.insert(0, remembered)
    return names[:MAX_NETWORK_TRIES]


def wait_for_address(previous: str | None, seconds: float = 12.0) -> str | None:
    """This laptop's address once it has one on the newly joined network."""
    deadline = time.time() + seconds
    address = lan_address()
    while time.time() < deadline and (address is None or address == previous):
        time.sleep(1)
        address = lan_address()
    return address


def search_saved_networks(wifi, remembered: str = "", find=None) -> str | None:
    """Switch this laptop between its saved Wi-Fi networks until the camera
    answers. Puts the laptop back where it was if the camera is on none."""
    find = find or (lambda before: find_camera(wait_for_address(before)))
    try:
        current = wifi.current_connection()
        names = networks_to_try(wifi.visible_networks(), wifi.saved_profiles(),
                                current.ssid if current else None, remembered)
    except Exception:
        return None
    if not names:
        return None
    original = current.ssid if current else None
    interface = current.interface if current else "Wi-Fi"
    print("  Not on this Wi-Fi. Trying the other Wi-Fi networks this laptop knows...")
    for name in names:
        print(f"    - {name}")
        before = lan_address()
        if not wifi.connect(name, None, interface, 20):
            continue
        camera = find(before)
        if camera:
            return camera
    if original:
        # Leave the laptop as we found it. A phone can briefly hide its
        # hotspot, so one failed attempt is not the end of it.
        for _ in range(3):
            if wifi.connect(original, None, interface, 20):
                break
            time.sleep(3)
    return None


def hand_over_to_setup_camera(wifi) -> str | None:
    """The camera is showing SETUP (it powered up before the hotspot was
    visible, or has never joined this network). Send it this laptop's Wi-Fi
    so it restarts onto it. Needs no answer from the operator unless Windows
    will not share the saved password."""
    connection = wifi.current_connection()
    if connection is None or connection.is_enterprise:
        return None
    print(f"\n  The camera is in SETUP. Sending it the details of '{connection.ssid}'.")
    password = "" if connection.is_open else wifi.saved_password(connection.profile)
    if password is None:
        print(f"  Windows did not share the saved password for '{connection.ssid}'.")
        print("  Type it below so the camera can join. Nothing appears while you type.")
        try:
            password = getpass("  Wi-Fi password: ")
        except (EOFError, KeyboardInterrupt):
            return None
    print("  This laptop leaves the Wi-Fi for about 20 seconds while it does this.")
    if not wifi.hand_over(connection, password):
        fail("The camera did not receive the network details.")
        return None
    print("  Camera is restarting onto this Wi-Fi. Looking for it...")
    deadline = time.time() + 60
    while time.time() < deadline:
        camera = find_camera(lan_address())
        if camera:
            return camera
        time.sleep(4)
    return None


def keep_looking(wifi, minutes: float = LOOK_MINUTES) -> str | None:
    """Give the operator time to sort out the phone without restarting."""
    banner("WAITING FOR THE CAMERA")
    print("  Still looking. Meanwhile check that:")
    print("    - the phone hotspot is ON, with Maximize Compatibility on")
    print("    - on an iPhone, the Settings > Personal Hotspot screen is OPEN")
    print("    - this laptop is on that hotspot")
    print("    - the camera is plugged in and its small screen is lit")
    print("  If the camera's screen says SETUP, this window sends it the hotspot")
    print("  details by itself once the laptop is on the hotspot.")
    print(f"\n  This keeps trying for {minutes:g} minutes. Leave this window open.")
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        if wifi:
            try:
                if wifi.setup_network_visible(0):
                    camera = hand_over_to_setup_camera(wifi)
                    if camera:
                        return camera
            except Exception:
                pass
        camera = find_camera(lan_address())
        if camera:
            return camera
        print("  ...still looking")
        time.sleep(5)
    return None


def on_phone_hotspot(ssid: str | None, host_ip: str | None) -> bool:
    """A laptop on a phone hotspot is where the camera should be: never move
    it off, because an iPhone may not let it back on."""
    if host_ip and host_ip.startswith("172.20.10."):
        return True
    return bool(ssid) and any(w in ssid.lower() for w in HOTSPOT_WORDS)


def look_here(seconds: float, remembered: str = "") -> str | None:
    """Keep looking on the current network, for a camera still starting up."""
    deadline = time.time() + seconds
    while True:
        camera = find_camera(lan_address(), remembered)
        if camera or time.time() >= deadline:
            return camera
        time.sleep(3)


def locate_camera(remembered_ip: str, remembered_wifi: str) -> str | None:
    """Every way of reaching the camera, quickest first, with no questions."""
    wifi = windows_wifi()
    print("  Looking for the camera...")
    host_ip = lan_address()
    camera = find_camera(host_ip, remembered_ip) if host_ip else None
    if camera:
        return camera
    if wifi:
        try:
            if wifi.setup_network_visible(0):
                camera = hand_over_to_setup_camera(wifi)
                if camera:
                    return camera
        except Exception:
            pass
    if host_ip:
        print("  No answer yet. Giving the camera time to finish starting up...")
        camera = look_here(BOOT_GRACE_S, remembered_ip)
        if camera:
            return camera
    if wifi and not on_phone_hotspot(current_ssid(wifi), lan_address()):
        camera = search_saved_networks(wifi, remembered_wifi)
        if camera:
            return camera
    return keep_looking(wifi)


def wait_for_backend(seconds: float = 25.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as r:
                return json.loads(r.read().decode()).get("ok", False) is not None
        except Exception:
            time.sleep(0.4)
    return False


# ------------------------------------------------------------------ main ----
def main() -> int:
    banner("SOLAR PANEL INSPECTOR")

    if not ensure_api_key():
        fail("Cannot start without an API key.")
        input("\n  Press Enter to close. ")
        return 1

    sys.path.insert(0, str(PROJECT))
    import uvicorn  # imported late so a missing venv fails in the .bat instead
    from backend.main import load_local_env

    load_local_env()

    config = uvicorn.Config(f"backend.main:app", host="0.0.0.0", port=PORT,
                            log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()

    print("\n  Starting the analysis service...")
    if not wait_for_backend():
        fail("The analysis service did not start. Close this window and try again.")
        input("\n  Press Enter to close. ")
        return 1

    settings = read_env()
    camera = locate_camera(settings.get("CAMERA_IP", ""), settings.get("CAMERA_WIFI", ""))
    host_ip = lan_address()
    print(f"  Analysis service: running on this computer  ({host_ip or 'no network'}:{PORT})")
    if camera:
        settings = read_env()
        remember = {"CAMERA_IP": camera}
        ssid = current_ssid(windows_wifi())
        if ssid:
            remember["CAMERA_WIFI"] = ssid  # tried first next time
        if any(settings.get(k) != v for k, v in remember.items()):
            settings.update(remember)  # remembered so the next run is instant
            write_env(settings)

    dashboard = f"http://localhost:{PORT}/"
    if camera:
        os.environ["CAMERA_IP"] = camera  # the service in this process reads it
        banner("READY")
        print(f"  Camera    : {camera}")
    else:
        banner("CAMERA NOT FOUND")
        print("  The dashboard will open anyway. Once the hotspot is on with its")
        print("  settings screen open, and the camera is plugged in, press")
        print("  Find camera in the dashboard, or close this window and start again.")
    print(f"  Dashboard : {dashboard}")
    print("\n  Opening the dashboard in your browser...")
    webbrowser.open(dashboard)

    print("\n  Leave this window open while you use the inspector.")
    print("  Closing it stops the analysis service.\n")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n  Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
