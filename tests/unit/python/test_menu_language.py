"""Tests for the language-based arc menu label override in EventRouter._parse_menu.

config.json's menu keys ARE the display strings (e.g. "NEWS" -> id "news"),
so translating the menu can't be a client-side lookup on the title — it has
to override by source id, server-side, before the title ever reaches the
browser.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

SERVICES_DIR = Path(__file__).resolve().parents[3] / "services"
sys.path.insert(0, str(SERVICES_DIR))

DEFAULT_MENU = {
    "PLAYING": "playing", "NEWS": "news", "WEATHER": "weather",
    "SPOTIFY": "spotify", "SCENES": "scenes", "SYSTEM": "system",
}


def _make_router(menu=None, language="auto", player_type="", volume=None):
    menu = DEFAULT_MENU if menu is None else menu
    volume = volume or {}

    def fake_cfg(*keys, default=None):
        if keys == ("menu",):
            return menu
        if keys == ("language",):
            return language
        if keys == ("player", "type"):
            return player_type
        if keys[:1] == ("volume",) and len(keys) == 2:
            return volume.get(keys[1], default)
        return default

    import router as router_mod
    # router.py does `from lib.config import cfg`, binding the name into its
    # own module namespace — patching lib.config.cfg wouldn't reach it, so
    # the mock has to replace router.cfg directly.
    with patch("router.cfg", side_effect=fake_cfg), \
         patch("lib.transport.Transport"), \
         patch("lib.volume_adapters.create_volume_adapter"), \
         patch("lib.volume_adapters.infer_volume_type", return_value="sonos"), \
         patch("lib.lydbro.LydbroHandler"):
        with patch.object(router_mod, "router_instance", MagicMock()):
            router = router_mod.EventRouter()
        # _parse_menu() runs during the async start(), not __init__ — call it
        # directly so this test doesn't need to drive the whole startup path.
        router._parse_menu()
    return router


def _titles(router):
    return {item["id"]: item["title"] for item in router._menu_order}


def test_default_language_keeps_config_titles_verbatim():
    router = _make_router(language="auto")
    assert _titles(router) == {
        "playing": "PLAYING", "news": "NEWS", "weather": "WEATHER",
        "spotify": "SPOTIFY", "scenes": "SCENES", "system": "SYSTEM",
    }


def test_danish_overrides_only_the_translated_ids():
    router = _make_router(language="da")
    titles = _titles(router)
    assert titles["news"] == "NYHEDER"
    assert titles["weather"] == "VEJR"
    assert titles["scenes"] == "SCENER"
    # Proper nouns / already-Danish-looking words are left as configured —
    # there's no MENU_LABELS entry for them.
    assert titles["spotify"] == "SPOTIFY"
    assert titles["system"] == "SYSTEM"


def test_danish_translates_the_injected_speakers_entry():
    """The SPEAKERS/join entry is injected in code, not read from config.json,
    so it needs the same override applied after insertion, not before."""
    router = _make_router(menu={"PLAYING": "playing"}, language="da", player_type="sonos")
    assert _titles(router)["join"] == "HØJTTALERE"


def test_unknown_language_falls_back_to_configured_titles():
    router = _make_router(language="fr")
    assert _titles(router)["news"] == "NEWS"


def test_todo_list_is_huskeliste_in_danish_and_to_do_otherwise():
    assert _titles(_make_router(menu={"TO-DO": "todo"}, language="da"))["todo"] == "HUSKELISTE"
    assert _titles(_make_router(menu={"TO-DO": "todo"}, language="en"))["todo"] == "TO-DO"
    assert _titles(_make_router(menu={"TO-DO": "todo"}, language="auto"))["todo"] == "TO-DO"


def test_contacts_is_kontakter_in_danish_and_contacts_otherwise():
    assert _titles(_make_router(menu={"CONTACTS": "contacts"}, language="da"))["contacts"] == "KONTAKTER"
    assert _titles(_make_router(menu={"CONTACTS": "contacts"}, language="en"))["contacts"] == "CONTACTS"
    assert _titles(_make_router(menu={"CONTACTS": "contacts"}, language="auto"))["contacts"] == "CONTACTS"


def test_dr_news_is_dr_nyheder_in_danish_and_dr_news_otherwise():
    """The key used to be the Danish title itself, so the entry stayed Danish
    with the device set to English."""
    assert _titles(_make_router(menu={"DR NEWS": "dr_news"}, language="da"))["dr_news"] == "DR NYHEDER"
    assert _titles(_make_router(menu={"DR NEWS": "dr_news"}, language="en"))["dr_news"] == "DR NEWS"
    assert _titles(_make_router(menu={"DR NEWS": "dr_news"}, language="auto"))["dr_news"] == "DR NEWS"


def test_dashboard_is_overblik_in_danish_and_dashboard_otherwise():
    assert _titles(_make_router(menu={"DASHBOARD": "dashboard"}, language="da"))["dashboard"] == "OVERBLIK"
    assert _titles(_make_router(menu={"DASHBOARD": "dashboard"}, language="en"))["dashboard"] == "DASHBOARD"
    assert _titles(_make_router(menu={"DASHBOARD": "dashboard"}, language="auto"))["dashboard"] == "DASHBOARD"


def test_upstream_additions_are_translated():
    """HOME, CAST and INPUT arrived with v0.12-v0.15 and had no Danish name.
    HOME and CAST are webpage entries, so their id comes from the menu key;
    INPUT is inserted by the router itself and never appears in config."""
    home = {"HOME": {"url": "softarc/home.html"}}
    assert _titles(_make_router(menu=home, language="da"))["home"] == "HJEM"
    assert _titles(_make_router(menu=home, language="en"))["home"] == "HOME"

    cast = {"CAST": {"url": "softarc/cast.html"}}
    assert _titles(_make_router(menu=cast, language="da"))["cast"] == "SKÆRM"
    assert _titles(_make_router(menu=cast, language="en"))["cast"] == "CAST"

    beolab5 = {"type": "powerlink", "speaker_type": "beolab5"}
    da = _make_router(menu={"SYSTEM": "system"}, language="da", volume=beolab5)
    assert _titles(da)["speaker_input"] == "INDGANG"
    en = _make_router(menu={"SYSTEM": "system"}, language="en", volume=beolab5)
    assert _titles(en)["speaker_input"] == "INPUT"
