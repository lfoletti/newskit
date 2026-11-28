"""Une synthèse suit sa notion quand le cerveau la range sous une autre clé (parité de K3, 28.11.2026)."""

from __future__ import annotations

import networkx as nx

from newskit import synthese


def graphe() -> nx.Graph:
    G = nx.Graph()
    G.add_node("concept_devoir_d_informer", node_type="concept", name="Duty to inform", name_fr="Devoir d'informer")
    G.add_node("concept_audit", node_type="concept", name="Audit", aliases='["AI audit"]')
    G.add_node("auteur_audit", node_type="auteur", name="Audit")
    G.add_node("concept_risque_a", node_type="concept", name="Risque")
    G.add_node("concept_risque_b", node_type="concept", name="Risque")
    return G


def notion(label: str) -> dict:
    return {"label": label, "phrases": [{"texte": "Une phrase payée."}]}


def test_la_synthese_passe_sous_la_cle_que_sa_notion_porte_aujourd_hui():
    notions = {"concept_duty_to_inform": notion("Devoir d'informer"), "concept_ai_audit": notion("AI audit")}
    assert synthese.suivre_les_cles(graphe(), notions, list(notions)) == 2
    assert set(notions) == {"concept_devoir_d_informer", "concept_audit"}  # le titre homonyme « Audit » ne compte pas
    assert notions["concept_audit"]["phrases"] == [{"texte": "Une phrase payée."}]


def test_un_libelle_ambigu_ou_inconnu_ne_designe_personne_et_une_cle_garde_sa_synthese():
    notions = {
        "concept_vieux_risque": notion("Risque"),
        "concept_disparue": notion("Notion disparue"),
        "concept_duty_to_inform": notion("Duty to inform"),
        "concept_devoir_d_informer": notion("Devoir d'informer"),
    }
    avant = dict(notions)
    parties = ["concept_vieux_risque", "concept_disparue", "concept_duty_to_inform"]
    assert synthese.suivre_les_cles(graphe(), notions, parties) == 0 and notions == avant
