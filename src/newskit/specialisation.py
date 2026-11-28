"""Spécialisations : poser, retirer, extraire un domaine entier de connaissance dans un cerveau CortexDB (Lauro,
27.11.2026 : « ajouter/supprimer simplement et proprement des domaines entiers de connaissance » ; 28.11.2026 :
« proprement, cliniquement, rapidement, et de manière réversible »).

Un domaine est un dossier :
  *.md, *.txt      un document par fichier, identifiant « <nom>:<fichier sans extension> », collection <nom>
  graphe.json      facultatif : {"<fichier sans extension>": {"entites": [{"name", "type", "description", "metadata"}],
                   "relations": [{"from", "to", "type"}]}}
  memoires.json    facultatif : [{"id", "content"}], mémoires sans document, identifiant « <nom>:<id> », au namespace
                   par défaut : elles sortent de toute recherche (Lauro, 28.11.2026 : « par défaut »)
  fusions.json     facultatif : [{"canonical", "aliases": [...]}], doublons à fondre dans le cerveau d'accueil

  python -m newskit.specialisation poser    --graphe G --dossier D [--nom N] [--a-blanc]
  python -m newskit.specialisation retirer  --graphe G --nom N [--a-blanc]
  python -m newskit.specialisation extraire --graphe G --nom N --vers D
  (--db chemin à la place de --graphe : un cerveau fermé hors de Newskit, sans encodeur)

Ce que le moteur fait, mesuré sur CortexDB 2.175.0 (dépôt alignement, essais/specialisations) :
- une entité de même nom est un seul nœud, partagé entre les collections : le domaine se relie au cerveau d'accueil
  par ses noms ; au retrait, l'entité propre au domaine part, l'entité partagée reste et perd ce document ;
- un doublon se fond à la pose, dans le paquet : l'entité du domaine s'écrit sous le nom de celle du cerveau
  d'accueil. La fusion du moteur (merge_entities) est écartée : son annulation lit l'historique, que chaque passage
  purge ; après une purge elle est refusée ;
- le retrait suit le manifeste écrit à la pose (chaque document y est noté avant d'être écrit : une pose interrompue
  reste retirable). Sans manifeste, rien n'est retiré ;
- restes connus d'un retrait : une entité partagée garde le nom de la collection dans sa propriété « collections »
  (sans effet sur une recherche bornée à cette collection) ; l'historique garde le texte jusqu'à la purge suivante.

Un passage du cerveau ne touche pas un domaine posé (il ne retire que les documents de son propre relevé). Une
reconstruction complète le perd : le poser de nouveau, le manifeste d'un domaine absent du cerveau ne s'y oppose pas.

Mesure (copie du cerveau d'ai-engineering, 221 554 nœuds ; 30 documents, 912 morceaux, 900 entités, 900 relations,
20 mémoires ; sans encodeur) : pose 1,5 s, retrait 0,5 s, extraction 12,7 s ; état après retrait identique à l'avant.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
import time
from pathlib import Path

# Propriétés d'une entité que le moteur tient lui-même, ou que l'outil porte à part : jamais dans « metadata ».
CLES_DU_MOTEUR = ("name", "collections", "source_document_ids", "aliases", "description")
CHAMPS_ENTITE = ("name", "type", "description", "metadata")


def lire_dossier(dossier: Path) -> dict:
    """Le paquet d'un domaine, lu de son dossier."""
    d = Path(dossier)

    def lire(nom: str, defaut):
        return json.loads((d / nom).read_text(encoding="utf-8")) if (d / nom).exists() else defaut

    return {
        "documents": sorted(p for p in d.iterdir() if p.suffix in (".md", ".txt")),
        "graphe": lire("graphe.json", {}),
        "memoires": lire("memoires.json", []),
        "fusions": lire("fusions.json", []),
    }


def fondre(graphe_du_document: dict, canon: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """Entités et relations d'un document, chaque doublon écrit sous le nom de l'entité du cerveau d'accueil. Deux
    entités devenues la même n'en font qu'une ; une relation devenue une boucle tombe."""
    entites: dict[str, dict] = {}
    for e in graphe_du_document.get("entites") or []:
        nom = canon.get(e["name"], e["name"])
        entites.setdefault(nom, {**{k: e[k] for k in CHAMPS_ENTITE if e.get(k)}, "name": nom})
    relations = [
        {**r, "from": canon.get(r["from"], r["from"]), "to": canon.get(r["to"], r["to"])}
        for r in graphe_du_document.get("relations") or []
    ]
    return list(entites.values()), [r for r in relations if r["from"] != r["to"]]


def poser(appel, nom: str, paquet: dict, noter, decoupe: dict | None = None) -> dict:
    """Écrit le domaine par `appel(outil, arguments)`. `noter(manifeste)` garde le manifeste avant chaque écriture."""
    canon = {alias: f["canonical"] for f in paquet["fusions"] for alias in f["aliases"]}
    m = {"nom": nom, "documents": [], "memoires": [], "fondus": canon, "pose_s": {}}
    t = time.monotonic()
    for p in paquet["documents"]:
        ident = f"{nom}:{p.stem}"
        m["documents"].append(ident)
        noter(m)
        d = appel(
            "ingest_document",
            {
                **(decoupe or {}),  # la découpe du cerveau d'accueil (puits_cortexdb.DECOUPE)
                "document_id": ident,
                "title": p.stem,
                "content": p.read_text(encoding="utf-8"),
                "collection": nom,
            },
        )
        morceau = (d.get("chunk_node_ids") or [])[:1]
        entites, relations = fondre(paquet["graphe"].get(p.stem) or {}, canon)
        if entites:
            appel("upsert_entities", {"document_id": ident, "entities": [{**e, "chunk_ids": morceau} for e in entites]})
        if relations:
            appel(
                "upsert_relations",
                {"document_id": ident, "relations": [{**r, "chunk_ids": morceau} for r in relations]},
            )
    m["pose_s"]["documents"] = round(time.monotonic() - t, 2)
    t = time.monotonic()
    for x in paquet["memoires"]:
        ident = f"{nom}:{x['id']}"
        m["memoires"].append(ident)
        noter(m)
        appel("memory_save", {"content": x["content"], "memory_id": ident})
    m["pose_s"]["memoires"] = round(time.monotonic() - t, 2)
    noter(m)
    return m


def retirer(appel, manifeste: dict, a_blanc: bool = False) -> dict:
    """Retire ce que le manifeste nomme, et rien d'autre. À blanc : le compte de ce qui partirait, sans écrire."""
    if a_blanc:
        compte: dict[str, int] = {}
        for ident in manifeste["documents"]:
            for k, v in appel("delete_document_graph", {"document_id": ident, "dry_run": True}).items():
                if isinstance(v, int) and not isinstance(v, bool):
                    compte[k] = compte.get(k, 0) + v
        return {
            "a_blanc": True,
            "documents": len(manifeste["documents"]),
            "memoires": len(manifeste["memoires"]),
            **compte,
        }
    duree, t = {}, time.monotonic()
    for ident in manifeste["documents"]:
        appel("delete_document_graph", {"document_id": ident})
        with contextlib.suppress(Exception):  # déjà retirée par un retrait interrompu
            appel("knowledge_delete", {"knowledge_id": ident})
    duree["documents"] = round(time.monotonic() - t, 2)
    t = time.monotonic()
    for ident in manifeste["memoires"]:
        with contextlib.suppress(Exception):
            appel("memory_delete", {"memory_id": ident})
    duree["memoires"] = round(time.monotonic() - t, 2)
    return {"retrait_s": duree}


def restes(db: Path, nom: str, memoires: list[str]) -> dict:
    """Ce que le cerveau tient encore du domaine, lu dans son fichier sans l'écrire."""
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        un = lambda sql, *a: c.execute(sql, a).fetchone()[0]  # noqa: E731
        p = f"{nom}:"
        return {
            "documents": un("select count(*) from documents where id like ? || '%'", p),
            "noeuds": un(
                "select count(*) from graph_nodes where id like 'doc:' || ? || '%' or id like 'chunk:' || ? || '%'",
                p,
                p,
            ),
            "morceaux": un("select count(*) from embeddings where doc_id like ? || '%'", p),
            "aretes": un("select count(*) from graph_edges where id like '%:' || ? || '%'", p),
            "entites_qui_le_citent": un(
                "select count(*) from graph_nodes, json_each(json_extract(properties, '$.source_document_ids')) "
                "where json_valid(properties) and json_each.value like ? || '%'",
                p,
            ),
            "memoires": sum(un("select count(*) from messages where id = ?", m) for m in memoires),
            "etiquettes": un(
                "select count(*) from graph_nodes, json_each(json_extract(properties, '$.collections')) "
                "where json_valid(properties) and json_each.value = ?",
                nom,
            ),
            "historique": un("select count(*) from graph_node_history where id like '%:' || ? || '%'", p),
        }
    finally:
        c.close()


RESTES_CONNUS = ("etiquettes", "historique")  # ce que le moteur laisse, sans effet sur une lecture


def extraire(db: Path, nom: str, vers: Path) -> dict:
    """Le dossier d'un domaine, tiré d'un cerveau sans l'écrire : les documents de la collection, les entités et les
    relations qu'ils affirment, les mémoires d'identifiant « <nom>:… »."""
    vers = Path(vers)
    vers.mkdir(parents=True, exist_ok=False)
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        court = lambda ident: ident[len(nom) + 1 :] if ident.startswith(nom + ":") else ident  # noqa: E731
        nom_de = lambda n: json.loads(c.execute("select properties from graph_nodes where id = ?", (n,)).fetchone()[0])[  # noqa: E731
            "name"
        ]
        documents = [
            r[0]
            for r in c.execute(
                "select distinct e.doc_id from embeddings e join collections k on k.id = e.collection_id "
                "where k.name = ? order by 1",
                (nom,),
            )
        ]
        graphe = {}
        for ident in documents:
            stem = court(ident).replace("/", "_").replace(":", "_")
            texte = c.execute("select content from documents where id = ?", (ident,)).fetchone()[0]
            (vers / f"{stem}.md").write_text(texte, encoding="utf-8")
            entites = []
            for genre, proprietes in c.execute(
                "select node_type, properties from graph_nodes, "
                "json_each(json_extract(properties, '$.source_document_ids')) "
                "where graph_nodes.id like 'entity:%' and json_each.value = ? order by graph_nodes.id",
                (ident,),
            ):
                p = json.loads(proprietes)
                e = {"name": p["name"], "type": genre}
                if p.get("description"):
                    e["description"] = p["description"]
                autres = {k: v for k, v in p.items() if k not in CLES_DU_MOTEUR and isinstance(v, str)}
                if autres:
                    e["metadata"] = autres
                entites.append(e)
            relations = [
                {"from": nom_de(a), "to": nom_de(b), "type": t}
                for a, b, t in c.execute(
                    "select from_node_id, to_node_id, edge_type from graph_edges "
                    "where id like 'edge:relation:%' and json_extract(properties, '$.document_id') = ? order by id",
                    (ident,),
                )
            ]
            if entites or relations:
                graphe[stem] = {"entites": entites, "relations": relations}
        memoires = [
            {"id": court(i), "content": t}
            for i, t in c.execute("select id, content from messages where id like ? || ':%' order by id", (nom,))
        ]
    finally:
        c.close()
    (vers / "graphe.json").write_text(json.dumps(graphe, ensure_ascii=False, indent=1), encoding="utf-8")
    (vers / "memoires.json").write_text(json.dumps(memoires, ensure_ascii=False, indent=1), encoding="utf-8")
    return {
        "documents": len(documents),
        "entites": sum(len(g["entites"]) for g in graphe.values()),
        "relations": sum(len(g["relations"]) for g in graphe.values()),
        "memoires": len(memoires),
    }


# --- L'écriture, sous le Python du client (cortexdb_client) ---------------------------------------------------------


def _client(a) -> int:
    """Le geste d'écriture, par l'adresse et le jeton d'un serveur ; sa dernière ligne est un JSON."""
    from cortexdb_client import CortexClient  # noqa: PLC0415

    try:
        from newskit import puits_cortexdb as pc  # noqa: PLC0415
    except ImportError:  # lancé comme script par le Python du client : le module voisin
        import puits_cortexdb as pc  # noqa: PLC0415

    manifeste = Path(a.manifeste)
    with CortexClient.connect(a.adresse, token=a.jeton) as client:
        appel = lambda outil, arguments: pc.appeler_outil(client, outil, arguments)  # noqa: E731
        if a.geste == "poser":
            noter = lambda m: manifeste.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")  # noqa: E731
            r = poser(appel, a.nom, lire_dossier(a.dossier), noter, pc.DECOUPE)
        else:
            r = retirer(appel, json.loads(manifeste.read_text(encoding="utf-8")), a.a_blanc)
    print(json.dumps(r, ensure_ascii=False))
    return 0


# --- L'ordonnance : quel cerveau, quel serveur ----------------------------------------------------------------------


@contextlib.contextmanager
def _serveur(graphe: str | None, db: Path):
    """(adresse, jeton) d'un serveur qui écrit dans ce cerveau : celui qui le sert déjà, sinon un serveur ouvert le
    temps du geste, avec l'encodeur du graphe (sans lui, CortexDB remplit un document neuf de vecteurs lexicaux)."""
    from newskit import cerveau_cortexdb as cc  # noqa: PLC0415

    journal = db.with_name(db.stem + ".specialisation.log")
    if graphe is None:
        with cc.Serveur(db, journal, delai=cc.CHAUFFE) as s:
            yield s.adresse, s.jeton
        return
    ecriture = cc.ecriture_servie(graphe)
    if ecriture:
        yield ecriture
    elif cc.servi(graphe):
        raise SystemExit(f"{graphe} : cerveau servi sans clé d'écriture ; aucun second écrivain n'est ouvert")
    else:
        with (
            cc.Encodeur(graphe, db.with_name(db.stem + ".encodeur.log")) as e,
            cc.Serveur(db, journal, e.url, e.dim, delai=cc.CHAUFFE) as s,
        ):
            yield s.adresse, s.jeton


def _ecrire(graphe: str | None, db: Path, geste: str, manifeste: Path, **options) -> dict:
    from newskit import cerveau_cortexdb as cc  # noqa: PLC0415

    python = str(cc.PYTHON_CLIENT) if cc.PYTHON_CLIENT.exists() else sys.executable
    with _serveur(graphe, db) as (adresse, jeton):
        args = [python, str(Path(__file__).resolve()), "_client", geste, "--adresse", adresse, "--jeton", jeton]
        args += ["--manifeste", str(manifeste)]
        for k, v in options.items():
            args += [f"--{k.replace('_', '-')}"] if v is True else [f"--{k.replace('_', '-')}", str(v)] if v else []
        r = cc.lancer_client(args)
    if r.returncode:
        raise SystemExit(f"{geste} : {(r.stdout + r.stderr)[-800:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Poser, retirer, extraire un domaine entier dans un cerveau CortexDB.")
    sp = ap.add_subparsers(dest="geste", required=True)
    for geste in ("poser", "retirer", "extraire"):
        p = sp.add_parser(geste)
        ou = p.add_mutually_exclusive_group(required=True)
        ou.add_argument("--graphe", help="un graphe de Newskit")
        ou.add_argument("--db", type=Path, help="un cerveau fermé, hors de Newskit (sans encodeur)")
        p.add_argument("--nom", required=geste != "poser", help="le nom du domaine (par défaut : celui du dossier)")
        if geste == "poser":
            p.add_argument("--dossier", type=Path, required=True)
        if geste == "extraire":
            p.add_argument("--vers", type=Path, required=True)
        else:
            p.add_argument("--a-blanc", action="store_true", help="compter sans écrire")
    c = sp.add_parser("_client")
    c.add_argument("quoi", choices=("poser", "retirer"))
    for o in ("--adresse", "--jeton", "--manifeste", "--nom", "--dossier"):
        c.add_argument(o)
    c.add_argument("--a-blanc", action="store_true")
    a = ap.parse_args(argv)
    if a.geste == "_client":
        a.geste = a.quoi
        return _client(a)

    if a.graphe:
        from newskit import cerveau_cortexdb as cc  # noqa: PLC0415

        db = cc.chemin_cerveau(a.graphe)
    else:
        db = a.db.resolve()
    if not db.exists():
        raise SystemExit(f"cerveau absent : {db}")
    registre = db.with_name(db.stem + ".specialisations")

    if a.geste == "extraire":
        t = time.monotonic()
        print(f"{a.nom} : {extraire(db, a.nom, a.vers)}, écrits dans {a.vers} en {time.monotonic() - t:.1f} s")
        return 0

    if a.geste == "poser":
        nom = a.nom or a.dossier.name
        manifeste = registre / f"{nom}.json"
        paquet = lire_dossier(a.dossier)
        compte = {k: len(paquet[k]) for k in ("documents", "memoires", "fusions")}
        if manifeste.exists() and restes(db, nom, [])["documents"]:
            raise SystemExit(f"{nom} : déjà posé (manifeste {manifeste}) ; le retirer d'abord")
        if a.a_blanc:
            print(f"{nom} : à blanc, {compte} ; rien n'est écrit")
            return 0
        registre.mkdir(exist_ok=True)
        m = _ecrire(a.graphe, db, "poser", manifeste, nom=nom, dossier=a.dossier.resolve())
        print(f"{nom} : posé, {compte}, {m['pose_s']} ; manifeste {manifeste}")
        return 0

    manifeste = registre / f"{a.nom}.json"
    if not manifeste.exists():
        raise SystemExit(f"{a.nom} : pas de manifeste ({manifeste}) ; rien n'est retiré")
    m = json.loads(manifeste.read_text(encoding="utf-8"))
    r = _ecrire(a.graphe, db, "retirer", manifeste, a_blanc=a.a_blanc)
    if a.a_blanc:
        print(f"{a.nom} : {r} ; rien n'est écrit")
        return 0
    reste = restes(db, a.nom, m["memoires"])
    print(f"{a.nom} : retiré, {r['retrait_s']} ; restes : {reste}")
    if any(v for k, v in reste.items() if k not in RESTES_CONNUS):
        print(f"{a.nom} : il reste quelque chose, le manifeste est gardé ({manifeste})", file=sys.stderr)
        return 1
    manifeste.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
