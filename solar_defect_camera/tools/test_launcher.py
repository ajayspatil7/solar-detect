"""The launcher's automatic camera search, with the Windows Wi-Fi calls replaced."""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
import launcher  # noqa: E402
import wifi_windows  # noqa: E402

N = wifi_windows.Network
HOTSPOT = "Krutika’s iPhone 14"


class FakeWifi:
    def __init__(self, current="Office", networks=None, saved=("Office", HOTSPOT, "Home"),
                 connects=True):
        self.current = SimpleNamespace(ssid=current, interface="Wi-Fi") if current else None
        self.networks = networks if networks is not None else [
            N("Office", "WPA2-Personal", 90, {1}),
            N("Home", "WPA2-Personal", 80, {6}),
            N(HOTSPOT, "WPA2-Personal", 40, {11}),
            N("Office 5G", "WPA2-Personal", 70, {149}),
            N("Corp", "WPA2-Enterprise", 99, {1}),
        ]
        self.saved, self.ok, self.joined = list(saved) + ["Office 5G", "Corp"], connects, []

    def current_connection(self): return self.current
    def visible_networks(self): return self.networks
    def saved_profiles(self): return self.saved
    def connect(self, ssid, password, interface="Wi-Fi", seconds=30):
        self.joined.append((ssid, password))
        if self.ok and self.current is not None:
            self.current.ssid = ssid
        return self.ok


def order(wifi, remembered=""):
    return launcher.networks_to_try(wifi.visible_networks(), wifi.saved_profiles(),
                                    wifi.current.ssid if wifi.current else None, remembered)


def test_phone_hotspots_are_tried_before_other_networks():
    assert order(FakeWifi()) == [HOTSPOT, "Home"]


def test_the_network_the_camera_was_last_on_goes_first():
    assert order(FakeWifi(), remembered="Home") == ["Home", HOTSPOT]


def test_networks_the_camera_cannot_join_are_skipped():
    names = order(FakeWifi())
    assert "Office 5G" not in names and "Corp" not in names and "Office" not in names


def test_unsaved_networks_are_not_tried():
    assert order(FakeWifi(saved=("Office",))) == []


def test_a_hidden_iphone_hotspot_is_still_tried_when_remembered():
    wifi = FakeWifi(networks=[N("Office", "WPA2-Personal", 90, {1})])
    assert order(wifi, remembered=HOTSPOT) == [HOTSPOT]


def test_search_stops_at_the_network_with_the_camera_and_uses_saved_passwords():
    wifi = FakeWifi()
    camera = launcher.search_saved_networks(
        wifi, find=lambda _: "172.20.10.2" if wifi.current.ssid == HOTSPOT else None)
    assert camera == "172.20.10.2"
    assert wifi.joined == [(HOTSPOT, None)]


def test_search_puts_the_laptop_back_when_the_camera_is_nowhere():
    wifi = FakeWifi()
    assert launcher.search_saved_networks(wifi, find=lambda _: None) is None
    assert wifi.joined == [(HOTSPOT, None), ("Home", None), ("Office", None)]


def test_search_with_nothing_to_try_changes_nothing():
    wifi = FakeWifi(saved=("Office",))
    assert launcher.search_saved_networks(wifi, find=lambda _: "x") is None
    assert wifi.joined == []


def locate_with(monkeypatch, wifi, address):
    """Run locate_camera with no camera anywhere and no waiting."""
    monkeypatch.setattr(launcher, "windows_wifi", lambda: wifi)
    monkeypatch.setattr(launcher, "lan_address", lambda: address)
    monkeypatch.setattr(launcher, "find_camera", lambda host, remembered="": None)
    monkeypatch.setattr(launcher, "wait_for_address", lambda before, seconds=12: address)
    monkeypatch.setattr(launcher, "keep_looking", lambda wifi: None)
    monkeypatch.setattr(launcher, "BOOT_GRACE_S", 0)
    wifi.setup_network_visible = lambda seconds: False
    return launcher.locate_camera("", "")


def test_a_laptop_on_a_phone_hotspot_is_never_moved_off_it(monkeypatch):
    wifi = FakeWifi(current=HOTSPOT)
    assert locate_with(monkeypatch, wifi, "172.20.10.3") is None
    assert wifi.joined == []


def test_a_laptop_on_other_wifi_tries_the_saved_networks(monkeypatch):
    wifi = FakeWifi()
    locate_with(monkeypatch, wifi, "10.0.0.5")
    assert wifi.joined[0] == (HOTSPOT, None)


def test_getting_back_to_the_original_network_is_retried(monkeypatch):
    monkeypatch.setattr(launcher.time, "sleep", lambda s: None)
    wifi = FakeWifi()
    attempts = []

    def flaky_connect(ssid, password, interface="Wi-Fi", seconds=30):
        attempts.append(ssid)
        return ssid != "Office" or attempts.count("Office") >= 2

    wifi.connect = flaky_connect
    launcher.search_saved_networks(wifi, find=lambda _: None)
    assert attempts.count("Office") == 2
