"""La nuit écrit dans le cerveau servi, comme le passage continu (Lauro, 28.11.2026, voie 2 : un seul écrivain).

Le passage du 27.11.2026 sur copie a duré 1 145 s pour 21 documents écrits : 552 s à ouvrir deux fois un serveur sur la
copie de 6 Go. Dans le cerveau servi, rien n'est copié, ouvert ni publié ; le relevé suit chaque écriture, pour qu'un
passage interrompu reprenne où il était."""

from __future__ import annotations

import json
import re
import types

import pytest

from newskit import cerveau_cortexdb as cc
from newskit import puits_cortexdb as pc
from test_plan_du_passage import DU_27_11, INDEXES, poste  # noqa: F401 — le poste sans serveur


def _v(ident, texte):
    return {"document": {"document_id": ident, "content": texte}, "entites": [], "relations": [], "origine": ident}


class Client:
    def __init__(self, absents=()):
        self.appels, self.absents = [], set(absents)


@pytest.fixture
def ecrivain(monkeypatch):
    """Un client dont chaque appel d'outil se note ; un retrait d'un document absent répond NOT_FOUND."""
    c = Client()

    def appeler(client, nom, args):
        client.appels.append((nom, args.get("document_id") or args.get("knowledge_id")))
        if nom == "delete_document_graph" and args["document_id"] in client.absents:
            raise RuntimeError("rpc error: code = NOT_FOUND")
        return {}

    monkeypatch.setattr(pc, "appeler_outil", appeler)
    return c


def test_le_releve_suit_chaque_ecriture(ecrivain):
    notes = []
    avant = {"a": pc.empreinte(_v("a", "x")), "b": pc.empreinte(_v("b", "ancien")), "r": "vieux"}
    ep = pc.EnPlace(ecrivain, avant, {}, noter=lambda i, h: notes.append((i, h)))
    ep.verser(_v("a", "x"), {})  # inchangé : rien au relevé, rien au serveur
    ep.verser(_v("b", "neuf"), {})
    ep.verser(_v("n", "ajout"), {})
    ep.retirer_absents()
    assert notes == [
        ("b", pc.EN_COURS),
        ("b", pc.empreinte(_v("b", "neuf"))),
        ("n", pc.EN_COURS),
        ("n", pc.empreinte(_v("n", "ajout"))),
        ("r", None),
    ]
    assert [a for a in ecrivain.appels if a[0] != "ingest_document"] == [
        ("delete_document_graph", "b"),
        ("delete_document_graph", "r"),
        ("knowledge_delete", "r"),
    ]


def test_un_comptage_ne_touche_pas_le_releve():
    notes = []
    ep = pc.EnPlace(None, {"b": "ancien"}, {}, compter=True, noter=lambda i, h: notes.append(i))
    ep.verser(_v("b", "neuf"), {})
    ep.retirer_absents()
    assert notes == []


def test_un_retrait_rejoue_apres_une_interruption_ne_s_arrete_pas(ecrivain):
    ecrivain.absents = {"r"}
    notes = []
    ep = pc.EnPlace(ecrivain, {"r": "vieux"}, {}, noter=lambda i, h: notes.append((i, h)))
    ep.retirer_absents()
    assert notes == [("r", None)]
    sans_releve = pc.EnPlace(ecrivain, {"r": "vieux"}, {})
    with pytest.raises(RuntimeError):  # sur une copie, un document absent reste une erreur
        sans_releve.retirer_absents()


def test_noter_au_releve_ecrit_remplace_et_retire(tmp_path):
    p = tmp_path / "g.empreintes.json"
    pc.noter_au_releve(p, "a", "1")
    pc.noter_au_releve(p, "b", pc.EN_COURS)
    pc.noter_au_releve(p, "a", None)
    assert json.loads(p.read_text(encoding="utf-8")) == {"b": "en cours"} and not list(tmp_path.glob("*.tmp"))


def test_un_document_relu_dans_le_cerveau_servi_ne_coute_que_sa_fabrication():
    sur_copie = cc.plan_du_passage(DU_27_11, {}, INDEXES)["en_place_s"]
    servi = cc.plan_du_passage(DU_27_11, {}, INDEXES, servi=True)["en_place_s"]
    assert servi == round(23017 * cc.S_PAR_DOCUMENT_SERVI + 3307 * 2.3 + 3307 * 0.19) and servi < sur_copie
    m = cc.mesures_apres({}, "en_place", {"inchanges": 1000, "ajoutes": 2}, 24.6, INDEXES, servi=True)
    assert m == {"s_par_document_servi": 0.02}  # la mesure du cerveau servi ne remplace pas celle de la copie


@pytest.fixture
def servi(poste, monkeypatch):  # noqa: F811
    (poste.dossier / "g.json").write_text(json.dumps({"encodeur": "n", "dimension": 4, "publie": True}), "utf-8")
    monkeypatch.setattr(cc, "ecriture_servie", lambda g: ("127.0.0.1:1", "cle"))
    for interdit in ("cloner", "Serveur", "Encodeur", "_publier_en_place_du_graphe", "_publier_du_graphe"):
        monkeypatch.setattr(
            cc, interdit, lambda *a, _n=interdit, **k: pytest.fail(f"{_n} : rien ne se copie ni ne s'ouvre")
        )
    monkeypatch.setattr(cc, "elaguer_journal", lambda c: pytest.fail("la base est ouverte par le serveur"))
    monkeypatch.setattr(cc, "elaguer_historique", lambda c: pytest.fail("la base est ouverte par le serveur"))
    poste.outils = []

    def outil(serveur, nom, args):
        poste.outils.append((serveur.adresse, serveur.jeton, nom, args))
        return {"nodes": 5, "edges": 7, "triples": 0}

    monkeypatch.setattr(cc, "appeler_outil", outil)
    monkeypatch.setattr(cc, "cles_tenues", lambda g: {"cles": 2})
    return poste


def test_la_nuit_ecrit_dans_le_cerveau_servi_sans_copie_ni_ouverture(servi):
    servi.compte, servi.duree = {"inchanges": 1000, "ajoutes": 2, "forme_d_avant": 3}, 20.0
    bilan = cc.construire("g")
    versement = servi.appels[-1]
    assert versement[versement.index("--adresse") + 1 :][:3] == ["127.0.0.1:1", "--jeton", "cle"]
    releve = str(servi.dossier / "g.empreintes.json")
    assert versement[-4:] == ["--empreintes-avant", releve, "--releve", releve]
    assert bilan["ecrit_dans"] == "cerveau servi" and bilan["publie"] and bilan["forme_d_avant"] == 3
    assert bilan["plan"] == cc.plan_du_passage(servi.compte, {}, INDEXES, servi=True)
    assert json.loads((servi.dossier / "g.json").read_text(encoding="utf-8"))["ecrit_dans"] == "cerveau servi"
    assert (servi.dossier / "g.db").read_bytes() == b"ancien"  # le fichier n'est ni remplacé ni publié


def test_sous_plafond_le_passage_trop_long_est_refuse_avant_d_ecrire_dans_le_cerveau_servi(servi):
    servi.compte = {"inchanges": 1000, "ajoutes": 2000}
    with pytest.raises(cc.PassageRefuse):
        cc.construire("g", plafond=1800)
    assert all("--compter" in a for a in servi.appels)


def test_des_morceaux_sans_vecteur_se_reparent_par_le_serveur_vivant(servi, monkeypatch):
    etats = iter(
        [{"lignes": 3, "a_encoder": 2, "sans_document": 0}] + [{"lignes": 3, "a_encoder": 0, "sans_document": 0}] * 3
    )
    monkeypatch.setattr(cc, "controle", lambda c, octets: next(etats))
    monkeypatch.setattr(cc, "publiable", lambda fin: fin["a_encoder"] == 0)
    appels = []

    def outil(serveur, nom, args):
        appels.append((serveur.adresse, serveur.jeton, nom))
        return {"repair": {"reembedded": 2}}

    monkeypatch.setattr(cc, "appeler_outil", outil)
    servi.compte = {"inchanges": 10, "ajoutes": 1}
    bilan = cc.construire("g")
    assert appels[0] == ("127.0.0.1:1", "cle", "vector_dimension_repair") and bilan["vecteurs_encodes"] == 2


def test_l_historique_s_elague_par_le_serveur_vivant_et_le_bilan_le_dit(servi):
    servi.compte, servi.duree = {"inchanges": 10, "ajoutes": 1, "sans_lecture": 8}, 5.0
    bilan = cc.construire("g")
    ((adresse, jeton, nom, args),) = servi.outils
    assert (adresse, jeton, nom) == ("127.0.0.1:1", "cle", "vacuum_graph")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", args["before"]) and "dry_run" not in args
    assert bilan["historique_elague"] == 12 and bilan["sans_lecture"] == 8
    assert bilan["cles"] == {"cles": 2}
    assert set(bilan["phases"]) == {"comptage_s", "versement_s", "controle_s", "entretien_s"}


def test_un_elagage_refuse_ne_defait_pas_le_passage(servi, monkeypatch, capsys):
    monkeypatch.setattr(cc, "appeler_outil", lambda *a: (_ for _ in ()).throw(RuntimeError("vacuum_graph : inconnu")))
    servi.compte = {"inchanges": 10, "ajoutes": 1}
    bilan = cc.construire("g")
    assert bilan["historique_elague"] is None and bilan["publie"]
    assert "historique non élagué" in capsys.readouterr().err


def test_sans_serveur_vivant_la_nuit_passe_sur_une_copie(poste):  # noqa: F811
    poste.compte = {"inchanges": 10, "ajoutes": 1}
    bilan = cc.construire("g")
    assert poste.clones and "ecrit_dans" not in bilan


def test_seul_un_graphe_continu_au_serveur_vivant_donne_une_cle_d_ecriture(monkeypatch, tmp_path):
    from newskit import config_sources as cfg
    from newskit import lecture_cortexdb as lc

    p = tmp_path / "adresse.json"
    p.write_text(json.dumps({"adresse": "a:1", "jeton": "lit", "jeton_ecriture": "ecrit", "pid": 1}), encoding="utf-8")
    monkeypatch.setattr(lc, "fichier_adresse", lambda g: p)
    etat = types.SimpleNamespace(continu=True, vivant=True)
    monkeypatch.setattr(cfg, "cerveau_continu", lambda g: etat.continu)
    monkeypatch.setattr(cc, "servi", lambda g: etat.vivant)
    assert cc.ecriture_servie("g") == ("a:1", "ecrit")
    etat.vivant = False
    assert cc.ecriture_servie("g") is None
    etat.vivant, etat.continu = True, False
    assert cc.ecriture_servie("g") is None


def test_des_cles_non_tenues_ne_defont_pas_le_passage(monkeypatch, capsys):
    from newskit import graphe_cerveau

    monkeypatch.setattr(graphe_cerveau, "tenir_les_cles", lambda g: (_ for _ in ()).throw(OSError("disque plein")))
    assert cc.cles_tenues("g") is None and "clés des tables non tenues" in capsys.readouterr().err


def _index_des_noms(chemin):
    import sqlite3  # noqa: PLC0415

    c = sqlite3.connect(chemin)
    c.execute(
        "CREATE VIRTUAL TABLE graph_node_folds_fts USING fts5(folded, content='', contentless_delete=1, tokenize='trigram')"
    )
    c.commit()
    return c


def test_la_fusion_a_la_suppression_se_coupe_une_fois_dans_l_index_des_noms(tmp_path):
    cerveau = tmp_path / "g.db"
    c = _index_des_noms(cerveau)
    assert ("deletemerge", 0) not in c.execute("SELECT k, v FROM graph_node_folds_fts_config").fetchall()
    assert cc.sans_fusion_a_la_suppression(cerveau) is True
    assert ("deletemerge", 0) in c.execute("SELECT k, v FROM graph_node_folds_fts_config").fetchall()
    (avant,) = c.execute("PRAGMA data_version").fetchone()
    assert cc.sans_fusion_a_la_suppression(cerveau) is True  # déjà posé : rien ne s'écrit
    assert c.execute("PRAGMA data_version").fetchone() == (avant,)


def test_un_cerveau_sans_index_des_noms_ne_fait_pas_echouer_le_passage(tmp_path, capsys):
    import sqlite3  # noqa: PLC0415

    cerveau = tmp_path / "vide.db"
    sqlite3.connect(cerveau).close()
    assert cc.sans_fusion_a_la_suppression(cerveau) is False
    assert "fusion à la suppression non coupée dans vide.db" in capsys.readouterr().err


def test_un_cerveau_absent_n_est_pas_cree_par_le_reglage(tmp_path):
    assert cc.sans_fusion_a_la_suppression(tmp_path / "absent.db") is False
    assert not (tmp_path / "absent.db").exists()


def test_la_construction_suit_l_index_des_vecteurs_du_serveur(monkeypatch, tmp_path):
    # 30.11.2026 : CortexDB 2.177.1 (#284) répare les vecteurs d'attente sous l'index binaire ; la construction
    # tourne avec le réglage des unités, comme le cerveau servi (le contournement du 29.11.2026 est retiré).
    monkeypatch.setenv("CORTEXDB_VECTOR_INDEX", "binary")
    monkeypatch.setenv("CORTEXDB_BINARY_OVERSAMPLE", "32")
    monkeypatch.setenv("CORTEXDB_WAL_AUTOCHECKPOINT", "off")
    env = cc.Serveur(tmp_path / "c.db", tmp_path / "j.log").env
    assert env["CORTEXDB_VECTOR_INDEX"] == "binary" and env["CORTEXDB_BINARY_OVERSAMPLE"] == "32"
    assert env["CORTEXDB_WAL_AUTOCHECKPOINT"] == "off"
