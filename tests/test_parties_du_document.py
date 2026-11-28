"""Chaque partie d'un document du cerveau ne se réécrit que si elle a changé (Lauro, 28.11.2026 : « ne fais plus
jamais de travail inutile », « arrête de faire les choses à moitié »). Incident : 394 fiches d'un graphe d'ingénierie
ne différaient que par la nature d'un concept (257 lignes en tout). Le passage effaçait chaque document puis le
reversait en entier : 35 000 morceaux de texte identique réencodés, 3,5 documents par minute, arrêté après 46 minutes.
Le texte, ses vecteurs, chaque entité et chaque relation se jugent désormais à part."""

from __future__ import annotations

import sqlite3

import numpy as np
import pytest

from newskit import cerveau_cortexdb as cc
from newskit import embeddings_locaux as el
from newskit import puits_cortexdb as pc


def _v(texte="le texte", nature="notion", relations=None, entites=None, meta="m"):
    return {
        "origine": "fiches/a.md",
        "sources": pc.empreinte_des_sources("fiche", "a", texte, nature, relations, entites, meta),
        "document": {"document_id": "a", "title": "A", "content": texte, "metadata": {"k": meta, "degre": "3"}},
        "entites": entites
        if entites is not None
        else [
            {"id": "e1", "name": "Alpha", "type": nature, "metadata": {"aussi": "[]"}},
            {"id": "e2", "name": "Beta", "type": "notion", "metadata": {"aussi": "[]"}},
        ],
        "relations": relations
        if relations is not None
        else [{"from": "e1", "to": "e2", "type": "uses", "extrait": "Alpha uses Beta"}],
    }


class Faux:
    """Le cerveau, vu par ses appels d'outils."""

    def __init__(self, inchange=True):
        self.appels, self.inchange = [], inchange

    def __call__(self, client, nom, args):
        self.appels.append((nom, args))
        if nom == "ingest_document":
            return {"chunk_node_ids": ["chunk:a:000"], "unchanged": self.inchange}
        if nom == "get_chunks":
            return {"chunks": [{"id": "chunk:a:000", "content": "Alpha uses Beta"}]}
        if nom == "upsert_entities":
            return {"entity_node_ids": [e["name"] for e in args["entities"]]}
        if nom == "upsert_relations":
            return {"written": len(args["relations"])}
        return {}

    def noms(self):
        return [n for n, _ in self.appels]


@pytest.fixture
def faux(monkeypatch):
    f = Faux()
    monkeypatch.setattr(pc, "appeler_outil", f)
    return f


def _passage(tmp_path, avant_v, faux, **options):
    """Un passage en place dont le relevé et les parties disent `avant_v` au cerveau."""
    parties = pc.Parties(tmp_path / "p.db")
    if avant_v is not None:
        parties.ecrire("a", pc.empreinte(avant_v), pc.parties(avant_v))
    bilan: dict = {}
    releve = {"a": pc.empreinte(avant_v)} if avant_v is not None else {"a": "s1:x|y"}
    return pc.EnPlace(object(), releve, bilan, parties=parties, **options), bilan, parties


# --- le jugement, partie par partie -----------------------------------------------------------------------------------


def test_les_parties_ne_dependent_pas_des_grandeurs_derivees():
    a, b = _v(), _v()
    b["document"]["metadata"]["degre"] = "9"
    assert pc.parties(a) == pc.parties(b)


@pytest.mark.parametrize(
    ("neuf", "attendu"),
    [
        (_v(), ("lot", [], [])),
        (_v(nature="model"), ("lot", ["e1"], [])),
        (
            _v(
                relations=[
                    {"from": "e1", "to": "e2", "type": "uses", "extrait": "Alpha uses Beta"},
                    {"from": "e2", "to": "e1", "type": "cites", "extrait": "x"},
                ]
            ),
            ("lot", [], ['["e2", "e1", "cites"]']),
        ),
        (
            _v(relations=[{"from": "e1", "to": "e2", "type": "uses", "extrait": "autre extrait"}]),
            ("lot", [], ['["e1", "e2", "uses"]']),
        ),
        (_v(texte="un autre texte"), ("refaire", [], [])),
        (_v(meta="autre"), ("refaire", [], [])),
        (_v(relations=[]), ("refaire", [], [])),
        (
            _v(entites=[{"id": "e1", "name": "Alpha", "type": "notion", "metadata": {"aussi": "[]"}}], relations=[]),
            ("refaire", [], []),
        ),
        (
            _v(
                entites=[
                    {"id": "e1", "name": "Alpha renommé", "type": "notion", "metadata": {"aussi": "[]"}},
                    {"id": "e2", "name": "Beta", "type": "notion", "metadata": {"aussi": "[]"}},
                ]
            ),
            ("refaire", [], []),
        ),
    ],
    ids=[
        "rien",
        "nature d'une entité",
        "relation ajoutée",
        "relation modifiée",
        "texte",
        "métadonnée du document",
        "relation retirée",
        "entité retirée",
        "entité renommée",
    ],
)
def test_l_ecart_dit_ce_qui_s_ecrit(neuf, attendu):
    assert pc.ecart(pc.parties(_v()), pc.parties(neuf)) == attendu


def test_une_vue_dont_le_texte_change_se_reverse_sans_effacement(tmp_path, faux):
    """Une vue du graphe n'a ni entité ni relation : rien n'est attaché à ses morceaux (181 vues, 28.11.2026)."""
    avant, neuf = _v(entites=[], relations=[]), _v(texte="un autre texte", entites=[], relations=[])
    assert pc.ecart(pc.parties(avant), pc.parties(neuf)) == ("texte", [], [])
    ep, bilan, _ = _passage(tmp_path, avant, faux)
    ep.verser({**neuf, "nature": "vue"}, {})
    assert faux.noms() == ["ingest_document"] and bilan["texte_seul"] == 1 and not bilan.get("lot_seul")
    plan = cc.plan_du_passage({"inchanges": 10, "remplaces": 181, "texte_seul": 181}, {}, (2, 160, 0))
    assert plan["effacements"] == 0 and plan["ecrits"] == 181 and plan["texte_seul"] == 181


def test_sans_parties_connues_le_document_se_refait():
    assert pc.ecart(None, pc.parties(_v())) == ("refaire", [], [])


def test_une_vue_aux_parties_inconnues_se_reverse_sans_effacement(tmp_path, faux):
    """Une vue n'a jamais de lot : le premier passage après la mise en service ne l'efface pas non plus."""
    neuf = _v(texte="un autre texte", entites=[], relations=[])
    assert pc.ecart(None, pc.parties(neuf), jamais_de_lot=True) == ("texte", [], [])
    assert pc.ecart(None, pc.parties(_v()), jamais_de_lot=True) == ("refaire", [], [])
    ep, bilan, _ = _passage(tmp_path, None, faux)
    ep.verser({**neuf, "nature": "vue"}, {})
    assert faux.noms() == ["ingest_document"] and bilan["texte_seul"] == 1


# --- le passage -------------------------------------------------------------------------------------------------------


def test_une_nature_changee_n_ecrit_que_son_entite(tmp_path, faux):
    ep, bilan, parties = _passage(tmp_path, _v(), faux)
    neuf = _v(nature="model")
    attendu = (pc.empreinte(neuf), pc.parties(neuf))  # avant le versement, qui rattache et modifie le lot
    ep.verser({**neuf, "nature": "fiche"}, {})
    assert "delete_document_graph" not in faux.noms()
    assert faux.noms() == ["ingest_document", "get_chunks", "upsert_entities"]
    (ecrites,) = [a["entities"] for n, a in faux.appels if n == "upsert_entities"]
    assert [(e["id"], e["type"], e["chunk_ids"]) for e in ecrites] == [("e1", "model", ["chunk:a:000"])]
    assert bilan["remplaces"] == 1 and bilan["lot_seul"] == 1
    assert parties.lire("a", attendu[0]) == attendu[1]


def test_des_morceaux_notes_epargnent_le_versement_du_document(tmp_path, faux):
    """Un document venu d'une reconstruction porte `_vectors: lexical` : reversé avec l'encodeur, CortexDB le
    réécrivait en entier, texte égal (1,2 à 1,4 s par document, 28.11.2026). Ses morceaux se notent à son écriture."""
    premier = pc.EnPlace(object(), {}, {}, parties=pc.Parties(tmp_path / "p.db"))
    v0 = _v()
    e0 = pc.empreinte(v0)
    premier.verser({**v0, "nature": "fiche"}, {})
    parties = pc.Parties(tmp_path / "p.db")
    assert parties.morceaux("a", e0) == ["chunk:a:000"] and "m" not in parties.lire("a", e0)
    del faux.appels[:]
    ep = pc.EnPlace(object(), {"a": e0}, {}, parties=parties)
    neuf = _v(nature="model")
    e1 = pc.empreinte(neuf)
    ep.verser({**neuf, "nature": "fiche"}, {})
    assert faux.noms() == ["get_chunks", "upsert_entities"]
    assert parties.morceaux("a", e1) == ["chunk:a:000"]


def test_des_morceaux_que_le_cerveau_ne_tient_plus_font_reverser_le_document(tmp_path, faux, monkeypatch):
    parties = pc.Parties(tmp_path / "p.db")
    v0 = _v()
    parties.ecrire("a", pc.empreinte(v0), pc.parties(v0), morceaux=["chunk:a:000", "chunk:a:001"])
    ep = pc.EnPlace(object(), {"a": pc.empreinte(v0)}, {}, parties=parties)
    ep.verser({**_v(nature="model"), "nature": "fiche"}, {})
    assert faux.noms() == ["get_chunks", "ingest_document", "get_chunks", "upsert_entities"]


def test_une_relation_ajoutee_n_ecrit_qu_elle(tmp_path, faux):
    ep, bilan, _ = _passage(tmp_path, _v(), faux)
    neuf = _v(
        relations=[
            {"from": "e1", "to": "e2", "type": "uses", "extrait": "Alpha uses Beta"},
            {"from": "e2", "to": "e1", "type": "cites", "extrait": "Alpha uses Beta"},
        ]
    )
    ep.verser({**neuf, "nature": "fiche"}, {})
    assert faux.noms() == ["ingest_document", "get_chunks", "upsert_relations"]
    (ecrites,) = [a["relations"] for n, a in faux.appels if n == "upsert_relations"]
    assert [(r["from"], r["to"], r["type"]) for r in ecrites] == [("e2", "e1", "cites")]
    assert all("extrait" not in r for r in ecrites)


@pytest.mark.parametrize("neuf", [_v(texte="un autre texte"), _v(relations=[])], ids=["texte", "relation retirée"])
def test_un_texte_change_ou_un_retrait_refait_le_document(tmp_path, faux, neuf):
    ep, bilan, parties = _passage(tmp_path, _v(), faux)
    attendu = (pc.empreinte(neuf), pc.parties(neuf))
    ep.verser({**neuf, "nature": "fiche"}, {})
    assert faux.noms()[:2] == ["delete_document_graph", "ingest_document"]
    assert bilan["remplaces"] == 1 and not bilan.get("lot_seul")
    assert parties.lire("a", attendu[0]) == attendu[1]


def test_sans_parties_connues_le_passage_refait_et_les_note(tmp_path, faux):
    ep, bilan, parties = _passage(tmp_path, None, faux)
    neuf = _v()
    attendu = (pc.empreinte(neuf), pc.parties(neuf))
    ep.verser({**neuf, "nature": "fiche"}, {})
    assert faux.noms()[0] == "delete_document_graph"
    assert parties.lire("a", attendu[0]) == attendu[1]


def test_un_document_inchange_note_ses_parties_sans_rien_ecrire(tmp_path, faux):
    v = _v()
    parties = pc.Parties(tmp_path / "p.db")
    ep = pc.EnPlace(object(), {"a": pc.empreinte(v)}, {}, parties=parties)
    assert ep.verser({**v, "nature": "fiche"}, {}) is None and faux.appels == []
    assert parties.lire("a", pc.empreinte(v)) == pc.parties(v)


def test_le_compte_distingue_le_lot_seul_sans_rien_ecrire(tmp_path, faux):
    ep, bilan, parties = _passage(tmp_path, _v(), faux, compter=True)
    neuf = _v(nature="model")
    ep.verser({**neuf, "nature": "fiche"}, {})
    assert faux.appels == [] and bilan["remplaces"] == 1 and bilan["lot_seul"] == 1
    assert parties.lire("a", pc.empreinte(neuf)) is None


def test_les_parties_d_un_autre_etat_du_cerveau_ne_servent_pas(tmp_path, faux):
    """Les parties valent pour l'empreinte que le relevé tient : un passage interrompu n'en fait pas croire d'autres."""
    parties = pc.Parties(tmp_path / "p.db")
    parties.ecrire("a", "autre empreinte", pc.parties(_v()))
    ep = pc.EnPlace(object(), {"a": pc.empreinte(_v())}, {}, parties=parties)
    ep.verser({**_v(nature="model"), "nature": "fiche"}, {})
    assert faux.noms()[0] == "delete_document_graph"


def test_le_plan_ne_compte_ni_ecriture_ni_effacement_pour_un_lot_seul():
    compte = {"inchanges": 1000, "remplaces": 400, "lot_seul": 394, "ajoutes": 44}
    plan = cc.plan_du_passage(compte, {}, (2, 160, 0))
    assert plan["ecrits"] == 50 and plan["effacements"] == 6 and plan["lot_seul"] == 394
    sans = cc.plan_du_passage({**compte, "lot_seul": 0}, {}, (2, 160, 0))
    assert plan["en_place_s"] < sans["en_place_s"] / 3


def test_le_passage_et_le_continu_tiennent_les_parties():
    from pathlib import Path

    src = Path(cc.__file__).parent
    assert '"--parties"' in cc.options_du_versement.__code__.co_consts or "--parties" in (
        src / "cerveau_cortexdb.py"
    ).read_text(encoding="utf-8")
    assert "parties=" in (src / "cerveau_continu.py").read_text(encoding="utf-8")


# --- la mémoire des vecteurs ------------------------------------------------------------------------------------------


class Encodeur:
    def __init__(self):
        self.vus = []

    def embed(self, textes):
        self.vus += list(textes)
        return [np.array([len(t), 1.5, 0.25], dtype="float64") for t in textes]


def test_un_texte_deja_encode_ne_se_recalcule_pas(tmp_path):
    m, enc = el.Memoire(tmp_path / "v.db", "modele", 3), Encodeur()
    premier = el.vecteurs(enc, m, ["a", "bb"])
    assert enc.vus == ["a", "bb"]
    second = el.vecteurs(enc, m, ["ccc", "a", "bb"])
    assert enc.vus == ["a", "bb", "ccc"]
    assert [list(v) for v in second[1:]] == [list(v) for v in premier] and list(second[0]) == [3.0, 1.5, 0.25]


def test_la_memoire_se_seme_du_cerveau_et_rend_ses_vecteurs(tmp_path):
    cerveau = tmp_path / "c.db"
    c = sqlite3.connect(cerveau)
    c.execute("CREATE TABLE embeddings (id TEXT, content TEXT, vector BLOB)")
    encode = b"\x03\x00\x00\x00" + np.array([7, 8, 9], dtype="<f4").tobytes()
    c.executemany(
        "INSERT INTO embeddings VALUES (?,?,?)",
        [("1", "déjà au cerveau", encode), ("2", "lexical", b"\x02\x00\x00\x00" + b"\0" * 8)],
    )
    c.commit()
    c.close()
    m, enc = el.Memoire(tmp_path / "v.db", "modele", 3), Encodeur()
    assert m.semer(cerveau) == 1
    assert [list(v) for v in el.vecteurs(enc, m, ["déjà au cerveau"])] == [[7.0, 8.0, 9.0]] and enc.vus == []
    assert m.semer(cerveau) == 0  # déjà semée : rien ne se relit


def test_un_autre_encodeur_vide_la_memoire(tmp_path):
    el.vecteurs(Encodeur(), el.Memoire(tmp_path / "v.db", "modele", 3), ["a"])
    enc = Encodeur()
    el.vecteurs(enc, el.Memoire(tmp_path / "v.db", "un autre modèle", 3), ["a"])
    assert enc.vus == ["a"]


def test_une_memoire_en_panne_ne_fait_pas_echouer_l_encodage(tmp_path):
    m, enc = el.Memoire(tmp_path / "v.db", "modele", 3), Encodeur()
    m.c.execute("DROP TABLE vecteurs")
    assert [list(v) for v in el.vecteurs(enc, m, ["a"])] == [[1.0, 1.5, 0.25]] and enc.vus == ["a"]


def test_sans_memoire_l_encodeur_calcule_tout():
    enc = Encodeur()
    assert len(el.vecteurs(enc, None, ["a", "a"])) == 2 and enc.vus == ["a", "a"]


def test_l_encodeur_d_un_passage_tient_sa_memoire():
    import inspect

    code = inspect.getsource(cc.Encodeur)
    assert '"--memoire"' in code and '"--semer"' in code


def test_un_document_se_verse_avec_la_decoupe_du_cerveau(tmp_path, faux):
    """CortexDB 2.175.0 découpe par défaut en morceaux de 300 mots avec 50 de recouvrement (120 et 0 avant, #248).
    Le 28.11.2026, après la montée de version, un passage a réécrit 674 documents d'ai-engineering en 300 mots à côté
    de 872 restés en 120 : la découpe se dit à chaque versement, elle ne suit plus le défaut du moteur."""
    ep, _, _ = _passage(tmp_path, _v(), faux)
    ep.verser({**_v(texte="un texte neuf"), "nature": "fiche"}, {})
    (ingestion,) = [a for n, a in faux.appels if n == "ingest_document"]
    assert (ingestion["chunk_size"], ingestion["chunk_overlap"]) == (120, 0)
