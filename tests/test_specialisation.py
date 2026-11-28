"""Spécialisations : poser, retirer, extraire un domaine entier d'un cerveau (newskit.specialisation)."""

import importlib.util
import json
import shutil
import sqlite3

import pytest

from newskit import cerveau_cortexdb as cc
from newskit import specialisation as sp


class FauxMoteur:
    """Ce que les outils de CortexDB tiennent, en mémoire : documents, entités par document, mémoires."""

    def __init__(self, panne_au=None):
        self.documents, self.entites, self.relations, self.memoires, self.appels = {}, {}, {}, {}, []
        self.panne_au = panne_au

    def __call__(self, outil, a):
        self.appels.append((outil, a))
        if outil == "ingest_document":
            if a["document_id"] == self.panne_au:
                raise RuntimeError("panne")
            self.documents[a["document_id"]] = a
            return {"chunk_node_ids": [f"chunk:{a['document_id']}:000"]}
        if outil == "upsert_entities":
            self.entites[a["document_id"]] = a["entities"]
        elif outil == "upsert_relations":
            self.relations[a["document_id"]] = a["relations"]
        elif outil == "memory_save":
            self.memoires[a["memory_id"]] = a
        elif outil == "delete_document_graph":
            if a.get("dry_run"):
                return {"chunk_nodes_deleted": 1, "document_node_deleted": True, "dry_run": True}
            self.entites.pop(a["document_id"], None)
            self.relations.pop(a["document_id"], None)
        elif outil == "knowledge_delete":
            del self.documents[a["knowledge_id"]]
        elif outil == "memory_delete":
            del self.memoires[a["memory_id"]]
        return {}


@pytest.fixture
def dossier(tmp_path):
    d = tmp_path / "hydraulique"
    d.mkdir()
    (d / "vanne.md").write_text("La vanne Zephyrine applique le protocole Kestrel.", encoding="utf-8")
    (d / "banc.md").write_text("Le banc Quillon teste Zephyrine.", encoding="utf-8")
    graphe = {
        "vanne": {
            "entites": [
                {"name": "Zephyrine", "type": "device", "description": "une vanne"},
                {"name": "Kestrel", "type": "protocol"},
                {"name": "Kestrel protocol", "type": "protocol"},
            ],
            "relations": [
                {"from": "Zephyrine", "to": "Kestrel protocol", "type": "uses"},
                {"from": "Kestrel protocol", "to": "Kestrel", "type": "same_as"},
            ],
        },
        "banc": {
            "entites": [{"name": "Quillon", "type": "bench"}, {"name": "Zephyrine", "type": "device"}],
            "relations": [{"from": "Quillon", "to": "Zephyrine", "type": "tests"}],
        },
    }
    (d / "graphe.json").write_text(json.dumps(graphe), encoding="utf-8")
    (d / "memoires.json").write_text(
        json.dumps([{"id": "fuite", "content": "Zephyrine fuit à 40 bar."}]), encoding="utf-8"
    )
    (d / "fusions.json").write_text(
        json.dumps([{"canonical": "Kestrel", "aliases": ["Kestrel protocol"]}]), encoding="utf-8"
    )
    return d


def test_la_pose_ecrit_chaque_document_sous_la_collection_du_domaine(dossier):
    moteur, notes = FauxMoteur(), []
    m = sp.poser(moteur, "hydraulique", sp.lire_dossier(dossier), notes.append)
    assert m["documents"] == ["hydraulique:banc", "hydraulique:vanne"]
    assert {d["collection"] for d in moteur.documents.values()} == {"hydraulique"}
    assert moteur.entites["hydraulique:banc"][0]["chunk_ids"] == ["chunk:hydraulique:banc:000"]


def test_un_doublon_s_ecrit_sous_le_nom_du_cerveau_d_accueil(dossier):
    moteur = FauxMoteur()
    sp.poser(moteur, "hydraulique", sp.lire_dossier(dossier), lambda m: None)
    assert [e["name"] for e in moteur.entites["hydraulique:vanne"]] == ["Zephyrine", "Kestrel"]
    relations = [(r["from"], r["to"], r["type"]) for r in moteur.relations["hydraulique:vanne"]]
    assert relations == [("Zephyrine", "Kestrel", "uses")]  # la relation devenue une boucle est tombée
    assert moteur.entites["hydraulique:vanne"][0]["description"] == "une vanne"


def test_les_memoires_vont_au_namespace_par_defaut(dossier):
    moteur = FauxMoteur()
    m = sp.poser(moteur, "hydraulique", sp.lire_dossier(dossier), lambda m: None)
    assert m["memoires"] == ["hydraulique:fuite"]
    assert "namespace" not in moteur.memoires["hydraulique:fuite"]


def test_une_pose_interrompue_reste_retirable(dossier):
    """Le document est noté au manifeste avant d'être écrit : la panne au second laisse les deux retirables."""
    moteur, notes = FauxMoteur(panne_au="hydraulique:vanne"), []
    with pytest.raises(RuntimeError):
        sp.poser(moteur, "hydraulique", sp.lire_dossier(dossier), lambda m: notes.append(json.loads(json.dumps(m))))
    assert notes[-1]["documents"] == ["hydraulique:banc", "hydraulique:vanne"]
    moteur.documents["hydraulique:vanne"] = {}  # ce que la panne aurait pu laisser
    sp.retirer(moteur, notes[-1])
    assert not moteur.documents and not moteur.entites


def test_le_retrait_suit_le_manifeste_et_rien_d_autre(dossier):
    moteur = FauxMoteur()
    moteur("ingest_document", {"document_id": "socle_1", "collection": "socle"})
    moteur("memory_save", {"memory_id": "mem_socle", "content": "x"})
    m = sp.poser(moteur, "hydraulique", sp.lire_dossier(dossier), lambda m: None)
    r = sp.retirer(moteur, m)
    assert set(moteur.documents) == {"socle_1"} and set(moteur.memoires) == {"mem_socle"}
    assert set(r["retrait_s"]) == {"documents", "memoires"}


def test_le_retrait_a_blanc_compte_sans_ecrire(dossier):
    moteur = FauxMoteur()
    m = sp.poser(moteur, "hydraulique", sp.lire_dossier(dossier), lambda m: None)
    avant = len(moteur.appels)
    r = sp.retirer(moteur, m, a_blanc=True)
    assert r == {"a_blanc": True, "documents": 2, "memoires": 1, "chunk_nodes_deleted": 2}
    assert all(a.get("dry_run") for _, a in moteur.appels[avant:]) and len(moteur.documents) == 2


def test_sans_manifeste_rien_n_est_retire(tmp_path):
    db = tmp_path / "c.db"
    db.write_bytes(b"")
    with pytest.raises(SystemExit, match="pas de manifeste"):
        sp.main(["retirer", "--db", str(db), "--nom", "hydraulique"])


# --- Sur le vrai moteur ----------------------------------------------------------------------------------------------


def _client_present() -> bool:
    """Le client se cherche sans l'importer : les tests du plafond exigent qu'il reste hors de ce processus."""
    return cc.PYTHON_CLIENT.exists() or importlib.util.find_spec("cortexdb_client") is not None


vrai_moteur = pytest.mark.skipif(not (cc.BINAIRE.exists() and _client_present()), reason="CortexDB absent de ce poste")


def _etat(db):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        e = {
            "noeuds": sorted(c.execute("select id, node_type, properties from graph_nodes").fetchall()),
            "aretes": sorted(c.execute("select id, from_node_id, to_node_id, edge_type from graph_edges").fetchall()),
            "documents": sorted(c.execute("select id, content from documents").fetchall()),
            "morceaux": sorted(c.execute("select id from embeddings").fetchall()),
            "memoires": sorted(c.execute("select id, content, session_id from messages").fetchall()),
        }
    finally:
        c.close()
    return e


def _sans_etiquette(etat, nom):
    """L'état sans le reste connu du moteur : le nom de la collection retirée sur une entité partagée."""
    retire = lambda p: json.dumps(
        {**json.loads(p), "collections": [c for c in json.loads(p).get("collections", []) if c != nom]}
    )  # noqa: E731
    return {**etat, "noeuds": [(i, t, retire(p) if i.startswith("entity:") else p) for i, t, p in etat["noeuds"]]}


@pytest.fixture
def socle(tmp_path):
    """Un cerveau d'accueil, posé par l'outil lui-même : un document, « Kestrel » et « Orwen », une mémoire."""
    d = tmp_path / "socle"
    d.mkdir()
    (d / "protocole.md").write_text("Kestrel est un protocole de mesure écrit par Orwen. " * 20, encoding="utf-8")
    graphe = {
        "protocole": {
            "entites": [{"name": "Kestrel", "type": "protocol"}, {"name": "Orwen", "type": "person"}],
            "relations": [{"from": "Orwen", "to": "Kestrel", "type": "authored"}],
        }
    }
    (d / "graphe.json").write_text(json.dumps(graphe), encoding="utf-8")
    (d / "memoires.json").write_text(
        json.dumps([{"id": "bar", "content": "Kestrel se rend en bar."}]), encoding="utf-8"
    )
    db = tmp_path / "accueil.db"
    with cc.Serveur(db, tmp_path / "accueil.log", delai=120):
        pass  # le moteur crée le cerveau vide
    assert sp.main(["poser", "--db", str(db), "--dossier", str(d)]) == 0
    return db


@vrai_moteur
def test_sur_le_vrai_moteur_le_retrait_rend_le_cerveau_d_avant_et_le_transfert_est_identique(
    socle, dossier, tmp_path, capsys
):
    second = tmp_path / "second.db"
    shutil.copy(socle, second)
    avant = _etat(socle)

    assert sp.main(["poser", "--db", str(socle), "--dossier", str(dossier)]) == 0
    pose = _etat(socle)
    entites = {i: json.loads(p) for i, _, p in pose["noeuds"] if i.startswith("entity:")}
    assert set(entites) == {
        "entity:kestrel",
        "entity:orwen",
        "entity:zephyrine",
        "entity:quillon",
    }  # le doublon est fondu
    assert entites["entity:kestrel"]["source_document_ids"] == ["socle:protocole", "hydraulique:vanne"]  # nœud partagé
    assert ("hydraulique:fuite",) in [m[:1] for m in pose["memoires"]]
    assert sp.restes(socle, "hydraulique", ["hydraulique:fuite"])["documents"] == 2

    assert sp.main(["extraire", "--db", str(socle), "--nom", "hydraulique", "--vers", str(tmp_path / "extrait")]) == 0
    assert sp.main(["poser", "--db", str(second), "--dossier", str(tmp_path / "extrait"), "--nom", "hydraulique"]) == 0
    assert _etat(second) == pose  # extrait puis posé ailleurs : le même cerveau, mémoires et descriptions comprises

    assert sp.main(["retirer", "--db", str(socle), "--nom", "hydraulique", "--a-blanc"]) == 0
    assert _etat(socle) == pose
    assert sp.main(["retirer", "--db", str(socle), "--nom", "hydraulique"]) == 0
    reste = sp.restes(socle, "hydraulique", ["hydraulique:fuite"])
    assert {k: v for k, v in reste.items() if k not in sp.RESTES_CONNUS} == dict.fromkeys(
        ("documents", "noeuds", "morceaux", "aretes", "entites_qui_le_citent", "memoires"), 0
    )
    assert _sans_etiquette(_etat(socle), "hydraulique") == _sans_etiquette(avant, "hydraulique")
    assert not (socle.with_name("accueil.specialisations") / "hydraulique.json").exists()

    assert sp.main(["poser", "--db", str(socle), "--dossier", str(dossier)]) == 0  # réversible : reposé, identique
    assert _etat(socle) == pose


def test_la_pose_dit_la_decoupe_du_cerveau_d_accueil(dossier):
    moteur = FauxMoteur()
    sp.poser(moteur, "hydraulique", sp.lire_dossier(dossier), lambda m: None, {"chunk_size": 120, "chunk_overlap": 0})
    assert {(d["chunk_size"], d["chunk_overlap"]) for d in moteur.documents.values()} == {(120, 0)}
