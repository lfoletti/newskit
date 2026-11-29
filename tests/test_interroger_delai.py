"""Un délai dépassé se dit « delai », pas « indisponible ». 29.11.2026 : la station reprenait une fois sur
« indisponible » ; après 30 s sans réponse, elle relançait la même recherche pendant que le moteur finissait la première,
et deux balayages du cerveau se gênaient (21 à 101 s pour une question sur ai-governance)."""

from __future__ import annotations

import socket
import urllib.error

import pytest

from newskit import interroger


def leve(e):
    def appeler(_outil, _args):
        raise e

    return appeler


@pytest.mark.parametrize(
    "panne", [TimeoutError("timed out"), socket.timeout("timed out"), urllib.error.URLError(TimeoutError("timed out"))]
)
def test_un_delai_depasse_se_dit_delai(monkeypatch, panne):
    monkeypatch.setattr(interroger, "cerveau", lambda: "c")
    assert interroger.repondre("ai", leve(panne)) == {"question": "ai", "sources": [], "erreur": "delai"}


@pytest.mark.parametrize(
    "panne", [ConnectionRefusedError(), urllib.error.URLError(ConnectionRefusedError()), RuntimeError("session")]
)
def test_une_autre_panne_reste_indisponible(monkeypatch, panne):
    monkeypatch.setattr(interroger, "cerveau", lambda: "c")
    assert interroger.repondre("ai", leve(panne)) == {"question": "ai", "sources": [], "erreur": "indisponible"}
