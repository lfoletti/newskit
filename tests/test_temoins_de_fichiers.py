"""Un document dont les fichiers n'ont pas bougé n'est ni lu ni fabriqué (Lauro, 28.11.2026 : « on peut aussi se baser
sur les metas des fichiers pour voir si un fichier a changé, plutôt que d'en lire les contenus »). Le passage fabriquait
chaque document pour en calculer l'empreinte, au comptage puis au passage : 300 s par nuit pour 23 284 documents."""

from __future__ import annotations

import json
import os
import sys
import time
import types

import pytest

from newskit import puits_cortexdb as pc
from test_nuit_alignee import A, B, depot  # noqa: F401 — un graphe de deux fiches, l'une avec lot


@pytest.fixture
def passage(depot, monkeypatch, capsys):  # noqa: F811
    """`passage(compter)` : un passage de la commande de la nuit avec les témoins ; rend (bilan, fiches fabriquées)."""
    monkeypatch.setitem(
        sys.modules,
        "cortexdb_client",
        types.SimpleNamespace(CortexClient=types.SimpleNamespace(connect=lambda *a, **k: _Connexion())),
    )
    monkeypatch.setattr(pc, "appeler_outil", lambda client, nom, args: {})
    releve, temoins = depot / "avant.json", depot / "g.temoins.json"
    vraie = pc.versement_d_une_fiche

    def passer(compter: bool = True) -> tuple[dict, list[str]]:
        fabriquees: list[str] = []
        argv = ["puits", "--graphe", "g", "--couche1", "--temoins", str(temoins), "--empreintes-avant", str(releve)]
        argv += ["--compter"] if compter else ["--adresse", "a", "--jeton", "j", "--releve", str(releve)]
        with monkeypatch.context() as m:
            m.setattr(sys, "argv", argv)
            m.setattr(pc, "versement_d_une_fiche", lambda s, *a: fabriquees.append(s) or vraie(s, *a))
            assert pc.main() == 0
        return json.loads(capsys.readouterr().out.strip().splitlines()[-1]), fabriquees

    passer.depot, passer.temoins, passer.releve = depot, temoins, releve
    return passer


class _Connexion:
    def __enter__(self):
        return object()

    def __exit__(self, *a):
        return None


def sans_duree(bilan: dict) -> dict:
    return {k: v for k, v in bilan.items() if k not in ("duree_s", "sans_lecture")}


def test_un_passage_qui_ecrit_pose_les_temoins_et_le_suivant_ne_fabrique_rien(passage):
    bilan, fabriquees = passage(compter=False)
    assert sorted(fabriquees) == sorted([A, B]) and bilan["ajoutes"] == 2 and "sans_lecture" not in bilan
    d = json.loads(passage.temoins.read_text(encoding="utf-8"))
    assert d["pour"] == {"temoins": 1, "forme": pc.FORME, "couche1": True} and len(d["fiches"]) == 2
    bilan2, fabriquees2 = passage()
    assert fabriquees2 == [] and (bilan2["inchanges"], bilan2["sans_lecture"], bilan2["ajoutes"]) == (2, 2, 0)


def test_le_bilan_est_le_meme_avec_et_sans_temoins(passage):
    passage(compter=False)
    avec, _ = passage()
    passage.temoins.unlink()
    sans, fabriquees = passage()
    assert len(fabriquees) == 2 and sans_duree(avec) == sans_duree(sans)
    assert avec["couche1_relations"] > 0 and avec["verses"] == 1 and avec["sans_lot"] == 1


def test_un_comptage_n_ecrit_pas_les_temoins(passage):
    passage()
    assert not passage.temoins.exists()


def test_une_fiche_dont_le_fichier_a_bouge_se_fabrique_et_l_empreinte_tranche(passage):
    passage(compter=False)
    p = passage.depot / B
    os.utime(p, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns + 10**9))  # touchée, contenu égal
    bilan, fabriquees = passage()
    assert fabriquees == [B] and (bilan["inchanges"], bilan["remplaces"], bilan["sans_lecture"]) == (2, 0, 1)
    p.write_text(p.read_text(encoding="utf-8").replace("Texte.", "Un autre texte."), encoding="utf-8")
    bilan, fabriquees = passage()
    assert fabriquees == [B] and (bilan["inchanges"], bilan["remplaces"]) == (1, 1)


def test_un_lot_qui_change_fait_fabriquer_sa_fiche(passage):
    passage(compter=False)
    lot = passage.depot / "graphe" / "g" / "lot.json"
    lot.write_text(lot.read_text(encoding="utf-8") + " ", encoding="utf-8")
    _, fabriquees = passage()
    assert fabriquees == [A]


def test_un_releve_change_par_un_autre_ecrivain_fait_fabriquer_la_fiche(passage):
    passage(compter=False)
    releve = json.loads(passage.releve.read_text(encoding="utf-8"))
    releve[pc.court(B)] = pc.EN_COURS  # le passage continu a commencé à l'écrire
    passage.releve.write_text(json.dumps(releve), encoding="utf-8")
    bilan, fabriquees = passage()
    assert fabriquees == [B] and bilan["remplaces"] == 1


def test_apres_sept_jours_un_passage_refabrique_tout_et_redate_le_controle(passage):
    passage(compter=False)
    d = json.loads(passage.temoins.read_text(encoding="utf-8"))
    d["entier_le"] = time.time() - 8 * 86400
    passage.temoins.write_text(json.dumps(d), encoding="utf-8")
    _, fabriquees = passage()
    assert len(fabriquees) == 2
    passage(compter=False)
    assert time.time() - json.loads(passage.temoins.read_text(encoding="utf-8"))["entier_le"] < 60
    d = json.loads(passage.temoins.read_text(encoding="utf-8"))
    d["entier_le"] = time.time() - 3 * 86400
    passage.temoins.write_text(json.dumps(d), encoding="utf-8")
    passage(compter=False)  # un passage aux témoins ne redate pas le contrôle d'ensemble
    assert time.time() - json.loads(passage.temoins.read_text(encoding="utf-8"))["entier_le"] > 2 * 86400


@pytest.mark.parametrize(
    ("change", "valable"),
    [
        ({}, True),
        ({"etats": [[1, 2], [3, 5]]}, False),
        ({"empreinte": "autre"}, False),
        ({"source": "sources/x/textes/aiact/aiact-art-5.md"}, False),  # ses désignations vivent ailleurs
    ],
)
def test_un_temoin_vaut_si_les_fichiers_et_le_releve_n_ont_pas_bouge(change, valable):
    t = {"etats": [[1, 2], [3, 4]], "ident": "i", "empreinte": "e", "source": "sources/a/x.md", **change}
    assert pc.temoin_valable(t, [[1, 2], [3, 4]], {"i": "e"}) is valable


def test_sans_temoin_sans_releve_ou_fichier_absent_la_fiche_se_fabrique():
    t = {"etats": [[1, 2], None], "ident": "i", "empreinte": "e", "source": "s"}
    assert not pc.temoin_valable(None, [[1, 2], [3, 4]], {"i": "e"})
    assert not pc.temoin_valable(t, [[1, 2], None], {"i": "e"})
    assert not pc.temoin_valable({**t, "etats": [[1, 2], [3, 4]]}, [[1, 2], [3, 4]], None)


def test_des_temoins_d_une_autre_forme_ou_illisibles_sont_ignores(tmp_path):
    p = tmp_path / "t.json"
    bon = {"pour": {"temoins": 1, "forme": pc.FORME, "couche1": True}, "entier_le": time.time(), "fiches": {"k": {}}}
    p.write_text(json.dumps(bon), encoding="utf-8")
    assert pc.lire_temoins(p, True, time.time()) == {"k": {}}
    assert pc.lire_temoins(p, False, time.time()) == {}  # autre réglage de la couche 1
    p.write_text("illisible", encoding="utf-8")
    assert pc.lire_temoins(p, True, time.time()) == {} and pc.lire_temoins(None, True, time.time()) == {}
