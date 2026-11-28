"""L'empreinte d'un versement suit le contenu, pas les grandeurs dérivées (Lauro, 28.11.2026 : « les "reconstructions
complètes" du cerveau font perdre un temps immense »). Le réancrage des synthèses (K3) avait changé la seule
`empreinte` de 6 197 notions, texte égal : le passage voulait réécrire 6 197 documents. Le relevé rejoint aussi ce que
le cerveau tient déjà, sans y écrire."""

from __future__ import annotations

import json
import sqlite3

import pytest

from newskit import cerveau_cortexdb as cc
from newskit import config_sources as cfg
from newskit import puits_cortexdb as pc


def _v(texte="x", empreinte="1", degre="3", autre="v"):
    meta = {"empreinte": empreinte, "degre": degre, "newskit_id": "concept_a", "k": autre}
    return {
        "document": {"document_id": "a", "title": "A", "content": texte, "metadata": meta},
        "entites": [],
        "relations": [],
    }


def test_une_grandeur_derivee_ne_change_pas_l_empreinte():
    assert pc.empreinte_fabriquee(_v()) == pc.empreinte_fabriquee(_v(empreinte="2", degre="9"))


@pytest.mark.parametrize("change", [{"texte": "y"}, {"autre": "w"}])
def test_le_contenu_change_l_empreinte(change):
    assert pc.empreinte_fabriquee(_v()) != pc.empreinte_fabriquee(_v(**change))


def test_l_empreinte_d_avant_est_reconnue_comme_forme_precedente():
    v = _v()
    assert pc.empreinte_fabriquee(v, derivees=True) != pc.empreinte(v)
    v["sources"] = pc.empreinte_des_sources("synthese", "a", "A", ["x"], [])
    assert pc.empreinte_fabriquee(v, derivees=True) in pc.empreintes_precedentes(v)
    bilan: dict = {}
    ep = pc.EnPlace(None, {"a": pc.empreinte_fabriquee(v, derivees=True)}, bilan, compter=True)
    v["origine"] = "pyramide/a"
    assert ep.verser(v, {}) is None and bilan["migres"] == 1 and bilan["remplaces"] == 0


def test_un_document_sans_grandeur_derivee_garde_son_empreinte():
    v = {"document": {"document_id": "f", "content": "x", "metadata": {"k": "v"}}, "entites": [], "relations": []}
    assert pc.empreinte(v) == pc.empreinte_fabriquee(v, derivees=True)


@pytest.mark.parametrize(
    ("ancien", "pareil"),
    [
        (
            {
                "title": "A",
                "content": "x",
                "metadata": json.dumps({"k": "v", "newskit_id": "concept_a", "empreinte": "0", "_grade": "g"}),
            },
            True,
        ),
        ({"title": "A", "content": "autre", "metadata": json.dumps({"k": "v", "newskit_id": "concept_a"})}, False),
        ({"title": "B", "content": "x", "metadata": json.dumps({"k": "v", "newskit_id": "concept_a"})}, False),
        ({"title": "A", "content": "x", "metadata": json.dumps({"k": "w", "newskit_id": "concept_a"})}, False),
        ({"title": "A", "content": "x", "metadata": "pas du json"}, False),
        (None, False),
    ],
)
def test_meme_document_compare_titre_texte_et_metadonnees_hors_derivees(ancien, pareil):
    assert cc.meme_document(ancien, _v()["document"], pc.DERIVEES) is pareil


def test_le_releve_rejoint_le_cerveau_sans_l_ecrire(monkeypatch, tmp_path):
    base = tmp_path / "graphe"
    (base / "synthese").mkdir(parents=True)
    notions = {
        "concept_a": {"label": "A", "phrases": [{"texte": "une phrase"}], "empreinte": "neuve", "degre": 4},
        "concept_b": {"label": "B", "phrases": [{"texte": "texte du jour"}], "empreinte": "neuve", "degre": 1},
        "concept_c": {"label": "C", "phrases": [{"texte": "inchangée"}], "empreinte": "e", "degre": 1},
    }
    (base / "synthese" / "notions.json").write_text(json.dumps({"notions": notions}), encoding="utf-8")
    monkeypatch.setattr(cc, "DOSSIER", tmp_path)
    monkeypatch.setattr(cfg, "chemins_du_graphe", lambda g: {"base": base})
    monkeypatch.setattr(cfg, "charger_droits_auteurs", lambda: {})
    monkeypatch.setattr(pc, "relayeur", lambda droits: None)
    v = {cid: pc.synthese_vers_cortexdb(cid, n, None) for cid, n in notions.items()}
    db = sqlite3.connect(tmp_path / "g.db")
    db.execute("CREATE TABLE documents (id TEXT, title TEXT, content TEXT, metadata TEXT)")
    for cid, contenu in (("concept_a", None), ("concept_b", "B\ntexte d'hier"), ("concept_c", None)):
        d = v[cid]["document"]
        meta = {**d["metadata"], "empreinte": "ancienne", "_ajout_du_moteur": "x"}
        db.execute(
            "INSERT INTO documents VALUES (?,?,?,?)",
            (d["document_id"], d["title"], contenu or d["content"], json.dumps(meta)),
        )
    db.commit()
    db.close()
    ident = {cid: x["document"]["document_id"] for cid, x in v.items()}
    releve = {
        ident["concept_a"]: "vieille",
        ident["concept_b"]: "vieille",
        ident["concept_c"]: pc.empreinte(v["concept_c"]),
    }
    (tmp_path / "g.empreintes.json").write_text(json.dumps(releve), encoding="utf-8")
    avant = (tmp_path / "g.db").read_bytes()

    compte = cc.aligner_releve("g", ecrire=False)
    assert json.loads((tmp_path / "g.empreintes.json").read_text(encoding="utf-8")) == releve  # le compte n'écrit rien
    bilan = cc.aligner_releve("g")
    assert (
        compte
        == bilan
        == {"graphe": "g", "syntheses": 3, "deja": 1, "alignees": 1, "a_reecrire": 1, "absentes_du_releve": 0}
    )
    apres = json.loads((tmp_path / "g.empreintes.json").read_text(encoding="utf-8"))
    assert apres[ident["concept_a"]] == pc.empreinte(v["concept_a"])  # même texte au cerveau : alignée
    assert apres[ident["concept_b"]] == "vieille"  # texte changé : reste à réécrire
    assert (tmp_path / "g.db").read_bytes() == avant  # le cerveau n'est pas écrit
