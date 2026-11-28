"""Une entité garde, d'un passage à l'autre, la clé sous laquelle les tables la rangent (K3, 3b ; 28.11.2026)."""

from __future__ import annotations

import json

from newskit import graphe_cerveau as gc

E = "entity:duty_to_inform"
NOMS = {"concept_duty_to_inform": ["Duty to inform"], "concept_devoir_d_informer": ["Duty to inform"], "concept_audit": ["Audit"]}  # fmt: skip


def test_la_cle_la_plus_employee_par_les_tables_l_emporte_sur_celle_du_dernier_lot():
    du_jour = {E: "concept_devoir_d_informer", "entity:audit": "concept_audit"}
    cles = gc.choisir_les_cles(du_jour, NOMS, {"concept_duty_to_inform": 3, "concept_devoir_d_informer": 1}, {})
    assert cles == {E: "concept_duty_to_inform"}  # l'entité d'un seul identifiant n'entre pas dans la table


def test_a_egalite_la_cle_du_jour_et_une_cle_choisie_ne_change_plus():
    du_jour = {E: "concept_devoir_d_informer"}
    assert gc.choisir_les_cles(du_jour, NOMS, {}, {}) == {E: "concept_devoir_d_informer"}
    deja = {E: "concept_duty_to_inform", "entity:partie": "concept_x"}
    plus_tard = gc.choisir_les_cles(du_jour, NOMS, {"concept_devoir_d_informer": 9}, deja)
    assert plus_tard == {E: "concept_duty_to_inform"}  # ni changée par l'usage, ni gardée pour une entité partie


def test_les_tables_du_graphe_se_comptent_par_dictionnaire(tmp_path):
    (tmp_path / "synthese").mkdir()
    (tmp_path / "synthese" / "notions.json").write_text(json.dumps({"notions": {"a": {}, "b": {}}, "phrases": 3}))
    (tmp_path / "francais.json").write_text(json.dumps({"libelles": {"a": ["x", "h"]}, "textes": {"a": ["y", "h"]}}))
    (tmp_path / "illisible.json").write_text("{")
    (tmp_path / "cles.json").write_text(json.dumps({"cles": {"a": "a"}}))
    assert gc.cles_des_tables(tmp_path, {"a", "b", "c"}) == {"a": 3, "b": 1}


def test_le_graphe_se_lit_sous_la_cle_stable(tmp_path, monkeypatch):
    import sqlite3

    p = tmp_path / "g.db"
    c = sqlite3.connect(p)
    for sql in gc.SCHEMA_CONNU.values():
        c.execute(sql)
    c.execute(
        "insert into graph_nodes (id, vector, node_type, properties) values (?, x'', ?, ?)",
        (E, "concept", json.dumps({"name": "Duty to inform", "newskit_id": "concept_devoir_d_informer"})),
    )
    c.commit()
    c.close()
    assert gc.lire(p).nodes[E]["newskit_id"] == "concept_devoir_d_informer"
    G = gc.lire(p, {E: "concept_duty_to_inform", "entity:absente": "x"})
    assert set(gc.sous_anciennes_cles(G)) == {"concept_duty_to_inform"}


def test_la_lecture_saute_les_morceaux_et_garde_tout_autre_noeud(tmp_path):
    import sqlite3

    p = tmp_path / "g.db"
    c = sqlite3.connect(p)
    for sql in gc.SCHEMA_CONNU.values():
        c.execute(sql)
    for i, ty in (("chunk:a:000", "chunk"), ("chunk;", "concept"), ("autre:x", "concept"), (E, "concept")):
        c.execute(
            "insert into graph_nodes (id, vector, node_type, properties) values (?, x'', ?, ?)",
            (i, ty, json.dumps({"name": i})),
        )
    c.commit()
    plan = " ".join(
        str(r[-1])
        for r in c.execute(
            "explain query plan select id from graph_nodes where retracted_at is null and valid_to is null "
            "and (id < 'chunk:' or id >= 'chunk;')"
        )
    )
    c.close()
    assert list(gc.lire(p)) == ["chunk;", "autre:x", E]  # dans l'ordre d'écriture
    assert "SEARCH" in plan and "SCAN" not in plan  # par l'index de l'identifiant, sans parcourir les morceaux
