"""La nuit ne lance jamais seule une reconstruction complète du cerveau, ni un passage prévu au-delà de son plafond
(Lauro, 28.11.2026 : « je ne veux plus jamais voir ce genre d'erreur », après 4 h de reconstruction non annoncée) :
le passage est refusé avant d'écrire, l'ancien cerveau reste servi, le bilan le signale."""

from __future__ import annotations

import pytest

from newskit import cerveau_cortexdb as cc
from newskit import config_sources as cfg
from newskit import routine_hebdo as rh


@pytest.mark.parametrize(
    ("mode", "force", "prevu", "refuse"),
    [
        ("complet", None, 14000, True),  # choisie seule par le plan : refusée
        ("complet", None, None, True),  # même sans prévision
        ("complet", "complet", 1200, False),  # demandée à la main, sous le plafond
        ("en_place", None, 2400, True),  # au-dessus du plafond
        ("en_place", None, 1200, False),
        ("en_place", None, None, False),
    ],
)
def test_le_plafond_refuse_la_reconstruction_non_demandee_et_le_passage_trop_long(mode, force, prevu, refuse):
    raison = cc.refus_du_plafond("g", mode, "en place prévu en 9000 s", force, prevu, 1800)
    assert bool(raison) is refuse
    if refuse:
        assert "refusé avant d'écrire" in raison
        # la commande refait le passage dans sa voie : jamais --complet pour un passage en place
        assert ("--complet" in raison) is (mode == "complet") and ("--plafond 3600" in raison) is (mode == "en_place")


def test_sans_plafond_rien_n_est_refuse():
    assert cc.refus_du_plafond("g", "complet", "", None, 99999, None) == ""


def test_la_nuit_passe_son_plafond_et_signale_le_refus(monkeypatch):
    vus = {}

    def lancer(j, libelle, args, **k):
        vus["args"] = args
        return False, "  g : refusé avant d'écrire, reconstruction complète (x) ; l'ancien cerveau reste servi."

    monkeypatch.setattr(rh, "lancer", lancer)
    monkeypatch.setattr(cfg, "verse_cortexdb", lambda g: True)
    monkeypatch.setattr(cfg, "cerveau_continu", lambda g: False)
    j = rh.Journal()
    signaux = []
    monkeypatch.setattr(j, "signal", signaux.append)
    rh.cerveau_cortexdb(j, "g", "")
    assert vus["args"][-2:] == ["--plafond", str(rh.PLAFOND_CERVEAU_S)]
    assert signaux and "refusé avant d'écrire" in signaux[0]


def test_le_compte_dit_ce_qui_change_par_nature_de_document():
    from newskit import puits_cortexdb as pc

    def v(ident, texte):
        return {"document": {"document_id": ident, "content": texte}, "entites": [], "relations": [], "origine": ident}

    bilan: dict = {}
    avant = {"a": pc.empreinte(v("a", "x")), "s": pc.empreinte(v("s", "ancienne"))}
    ep = pc.EnPlace(None, avant, bilan, compter=True)
    vus: dict = {}
    ep.verser(v("a", "x"), vus)
    ep.verser({**v("s", "réécrite"), "nature": "synthese"}, vus)
    ep.verser({**v("n", "neuve"), "nature": "vue"}, vus)
    assert bilan["par_nature"] == {"fiche": {"inchanges": 1}, "synthese": {"remplaces": 1}, "vue": {"ajoutes": 1}}
    assert (bilan["inchanges"], bilan["remplaces"], bilan["ajoutes"]) == (1, 1, 1)
    plan = cc.plan_du_passage(bilan, {}, (2, 160, 0))
    assert plan["par_nature"]["synthese"] == {"remplaces": 1}


def test_sous_plafond_le_plan_ne_choisit_pas_seul_la_reconstruction():
    import inspect

    plan = {"en_place_s": 478, "complet_s": 320}
    assert cc.mode_selon_le_plan("en_place", "", plan, None)[0] == "complet"  # hors plafond : la moins longue
    assert cc.mode_selon_le_plan("en_place", "", plan, "en_place") == ("en_place", "")
    assert '"en_place" if plafond is not None else force' in inspect.getsource(cc._construire)
    assert cc.refus_du_plafond("g", "en_place", "", None, 478, 1800) == ""


def test_la_nuit_signale_ce_que_le_passage_continu_n_a_pas_pu_faire(monkeypatch, tmp_path):
    from newskit import cerveau_continu as ct
    from newskit import cerveau_cortexdb as cc

    monkeypatch.setattr(rh, "lancer", lambda j, libelle, args, **k: (True, ""))
    monkeypatch.setattr(rh, "alias_sans_cible", lambda g: [])
    monkeypatch.setattr(cfg, "verse_cortexdb", lambda g: True)
    monkeypatch.setattr(cfg, "cerveau_continu", lambda g: True)
    monkeypatch.setattr(cc, "DOSSIER", tmp_path)
    ct.ecrire_etat("g", {"refus": "412 synthèses à écrire, plus de 300 par passage"})
    j, signaux = rh.Journal(), []
    monkeypatch.setattr(j, "signal", signaux.append)
    rh.cerveau_cortexdb(j, "g", "", court=False)
    assert signaux == ["cerveau continu : 412 synthèses à écrire, plus de 300 par passage"]
