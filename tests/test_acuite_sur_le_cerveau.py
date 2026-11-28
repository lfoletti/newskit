"""L'acuité lit le graphe sous les noms du cerveau (`node_type`, `_source`). Parité de K3, 28.11.2026 : restée sur
`kind` et `source_file`, elle rendait une corroboration de 0 notion et une fraîcheur sans date, sans échouer."""

from __future__ import annotations

from datetime import date

import networkx as nx

from newskit import acuite


def graphe() -> nx.Graph:
    G = nx.Graph()
    G.add_node("entity:fiche_a", node_type="article", _source="sources/a/2026-11-20_a.md", date="2026-11-20")
    G.add_node("entity:fiche_b", node_type="article", _source="sources/b/2026-11-26_b.md", date="2026-11-26")
    G.add_node("entity:risque", node_type="concept", _source="sources/a/2026-11-20_a.md")
    G.add_node("entity:audit", node_type="concept", _source="sources/a/2026-11-20_a.md")
    G.add_edge("entity:fiche_a", "entity:risque", _source="sources/a/2026-11-20_a.md")
    G.add_edge("entity:fiche_b", "entity:risque", _source="sources/b/2026-11-26_b.md")
    G.add_edge("entity:fiche_a", "entity:audit", _source="sources/a/2026-11-20_a.md")
    return G


def test_la_corroboration_compte_les_fiches_et_les_sources_des_notions():
    c = acuite.corroboration(graphe())
    assert (c["notions"], c["deux_fiches"], c["deux_sources"]) == (2, 0.5, 0.5)


def test_la_fraicheur_date_le_graphe_par_ses_fiches(monkeypatch, tmp_path):
    monkeypatch.setattr(acuite.cfg, "dossiers_du_graphe", lambda g: [])
    monkeypatch.setattr(acuite.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": ""})())
    f = acuite.fraicheur("g", graphe(), date(2026, 11, 28))
    assert (f["dernier"], f["age_jours"]) == ("2026-11-26", 2)
