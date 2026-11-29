#!/usr/bin/env python3
"""Le cerveau CortexDB d'un graphe, mis à jour à chaque passage (CortexDB est la base du moteur, porteur,
22.10.2026 ; CHANTIER_PILOTE_CORTEXDB.md). Aucun appel au modèle : les lots et les synthèses déjà payés se versent tels
quels (puits_cortexdb.py), les vecteurs viennent de l'encodeur local du graphe.

En place (B15, mainteneur, 2 novembre 2026), dès CortexDB v2.143.0 et quand le cerveau précédent a ses empreintes
(<graphe>.empreintes.json) : un clone APFS de l'ancien cerveau (aucune place tant qu'on n'y écrit pas) reçoit les seuls
versements changés, ajoutés ou retirés (puits_cortexdb.EnPlace), l'encodeur n'encode que les morceaux neufs, et le clone
remplace l'ancien par renommage ; il se compacte quand ses pages libres passent COMPACTER. Sinon, reconstruction
complète, et le bilan dit pourquoi (`mode`). `--complet` force la reconstruction ; `--en-place` la refuse (arrêt).
Une reconstruction complète demande PLACE_COMPLETE fois l'ancien cerveau en place libre : sans elle, le passage se fait
en place s'il le peut, sinon il s'arrête avant d'écrire et l'ancien cerveau reste.

La reconstruction complète date de CortexDB v2.136.0, qui ne mettait pas un document à jour (morceaux en trop,
vecteurs laissés par `delete_document_graph`, corrigés en v2.137.0) ; elle sert de banc au versement en place, et :
- le vecteur d'un morceau inchangé (même identifiant, même texte, même encodeur) est repris de l'ancien cerveau ;
- `vector_dimension_repair` n'encode que le reste, puis la provenance qu'il efface (doc_id, metadata, acl) revient
  de la copie gardée avant ;
- le journal des changements (`change_log`, un quart du fichier) est vidé après le versement, le cerveau compacté à la
  publication (un graphe audio 833 → 563 Mo, mesure identique) ;
- le cerveau neuf ne remplace l'ancien que complet (tout encodé, aucun morceau sans document).

Plafond (Lauro, 28.11.2026 : « je ne veux plus jamais voir une reconstruction "silencieuse" du cerveau ») : sous
`--plafond <s>`, que la routine de nuit passe toujours, une reconstruction complète non demandée ou un passage prévu
au-delà du plafond s'arrête avant d'écrire (sortie 3), l'ancien cerveau reste servi et le bilan le signale avec la
commande à lancer après accord. Le premier cerveau d'un graphe se construit sans plafond.

    python3 -m newskit.cerveau_cortexdb --graphe <graphe> [--reprendre-de <cerveau.db> …]   # même encodeur seulement
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from newskit.commun import CODE, RACINE  # noqa: E402 — deux racines, le code et les données (N1)

BINAIRE = Path(
    os.environ.get("CORTEXDB_BINAIRE") or Path.home() / ".local" / "bin" / "cortexdb-grpc"
)  # deployer_cortexdb.py (C1)
PYTHON_CLIENT = RACINE / "cache" / "pilote_cortexdb" / "venv" / "bin" / "python"  # cortexdb_client
# Le chemin que reçoit le Python du client : un lien vers le paquet Newskit, rien d'autre (13.11.2026).
CHEMIN_CLIENT = RACINE / "cache" / "pilote_cortexdb" / "chemin"
DOSSIER = Path(os.environ.get("CORTEXDB_DOSSIER") or RACINE / "cache" / "cortexdb")  # un banc écrit ailleurs
EN_PLACE_DES = (
    2,
    143,
    0,
)  # D6 : delete_document_graph + knowledge_delete ne laissent rien (liliang-cn/cortexdb#122, #123)
# Le plan d'un passage (mainteneur, 27.11.2026 : « une reconstruction complète n'est en réalité presque jamais
# nécessaire et elle est coûteuse en temps ») : la durée prévue de chaque voie, et la moins coûteuse. Coûts de départ,
# mesurés sur un graphe de gouvernance ; chaque passage met à jour ceux de son graphe au bilan (`mesures_apres`).
# - Reconstruction complète du 19.11.2026 : 21 406 documents en 11 638 s, vecteurs repris de l'ancien cerveau, dont
#   Sa part fixe (serveur, encodeur, contrôle) n'est pas mesurée : 320 s, à vue de nez.
S_PAR_DOCUMENT = 0.53
S_FIXE_COMPLET = 320.0
# - Passages en place du 19.11.2026 (87 documents écrits, 28 effacements, 522 s) et du 27.11.2026 (830 écrits, 682
#   effacements, 2 325 s) : leur écart donne 2,3 s par document écrit, encodage compris. Passage en place du 27.11.2026
#   à 9 h 59, newskit 0.1.85 (21 écrits, 19 effacements, 292 alias fondus, 1 145 s) : le reste (comptage, clone,
#   encodeur, relecture des documents, fusion des alias, contrôle) fait 1 100 s pour 23 017 documents. Il croît avec
#   la taille du cerveau : 0,048 s par document. Un passage qui n'écrit rien coûte ainsi toujours moins qu'une
#   reconstruction, quelle que soit la taille du cerveau.
S_PAR_ECRIT_EN_PLACE = 2.3
S_PAR_DOCUMENT_EN_PLACE = 0.048
# - Dans le cerveau servi (28.11.2026), sans copie ni ouverture de serveur : il reste la fabrication des documents, au
#   comptage puis au passage. Mesuré le 28.11.2026 : 23 284 documents comptés en 150 s environ, soit 0,013 s pour les
#   deux. Le passage du 27.11 sur copie (1 145 s pour 21 écritures) en passait 552 à ouvrir deux fois le serveur.
S_PAR_DOCUMENT_SERVI = 0.013
# - Un effacement : un remplacement est un appel à delete_document_graph, un retrait deux (avec knowledge_delete).
#   Avant CortexDB v2.154.0, chacun lit tout le graphe : 4,0 s (14.11.2026, 972 appels). Depuis, des index de
#   provenance (liliang-cn/cortexdb#190) : 0,19 s au pire mesuré (copie du même graphe, 16.11.2026).
INDEX_PROVENANCE_DES = (2, 154, 0)
S_PAR_EFFACEMENT = 4.0
S_PAR_EFFACEMENT_INDEXES = 0.19
# Un document dont seul le lot a changé : le texte reversé à l'identique (rien n'est écrit), ses morceaux relus,
# quelques entités ou relations écrites. Valeur de départ, à remplacer par la mesure du premier passage.
S_PAR_LOT_SEUL = 0.5
ECRITS_POUR_MESURER = 100  # en dessous, un passage en place mesure le coût d'un document relu, pas d'un écrit
PART_REECRITE = 0.1  # part du cerveau à remplacer au-delà de laquelle le plan le signale
DEPASSEMENT = 0.15  # écart à la durée prévue au-delà duquel le bilan demande un contrôle (mainteneur, 02.11.2026)
COMPACTER = 0.15  # part de pages libres au-delà de laquelle le cerveau en place se compacte
# Une reconstruction complète garde l'ancien cerveau jusqu'à la publication et écrit le neuf à côté, puis sa copie
# compacte. Un graphe de gouvernance, 15.11.2026 : ancien 4,0 Go, neuf à 4,2 Go et pas fini quand le disque s'est rempli.
PLACE_COMPLETE = 2  # place libre demandée, en multiple de l'ancien cerveau et de son journal


def version_binaire(binaire: Path = None) -> tuple[int, ...]:
    r = subprocess.run([str(binaire or BINAIRE), "-version"], capture_output=True, text=True, timeout=60)
    v = (r.stdout.split() or ["v0"])[-1].lstrip("v").split("+")[0]
    return tuple(int(x) for x in v.split(".")[:3] if x.isdigit())


def mode_du_passage(
    cible: Path, empreintes: Path, version: tuple[int, ...], force: str | None = None
) -> tuple[str, str]:
    """('en_place' | 'complet', raison). `force` : 'complet' ou 'en_place' ; un en place impossible et forcé arrête."""
    if force == "complet":
        return "complet", "demandé"
    raison = (
        (
            ""
            if version >= EN_PLACE_DES
            else f"CortexDB {'.'.join(map(str, version))} < {'.'.join(map(str, EN_PLACE_DES))}"
        )
        or ("" if cible.exists() else "aucun cerveau précédent")
        or ("" if empreintes.exists() else "cerveau précédent sans empreintes")
    )
    if raison and force == "en_place":
        raise SystemExit(f"  en place impossible : {raison}")
    return ("complet", raison) if raison else ("en_place", "")


def couts(mesures: dict, version: tuple[int, ...], servi: bool = False) -> dict:
    """Les coûts d'un passage pour ce graphe : ceux que ses passages précédents ont mesurés, sinon ceux de départ.
    `servi` : le passage écrit dans le cerveau servi, un document relu n'y coûte que sa fabrication."""
    return {
        "s_par_document": mesures.get("s_par_document", S_PAR_DOCUMENT),
        "s_par_ecrit_en_place": mesures.get("s_par_ecrit_en_place", S_PAR_ECRIT_EN_PLACE),
        "s_par_document_en_place": mesures.get("s_par_document_servi", S_PAR_DOCUMENT_SERVI)
        if servi
        else mesures.get("s_par_document_en_place", S_PAR_DOCUMENT_EN_PLACE),
        "s_par_effacement": S_PAR_EFFACEMENT_INDEXES if version >= INDEX_PROVENANCE_DES else S_PAR_EFFACEMENT,
    }


def _documents(compte: dict) -> int:
    return sum(compte.get(k, 0) for k in ("inchanges", "migres", "remplaces", "ajoutes"))


def plan_du_passage(compte: dict, mesures: dict, version: tuple[int, ...], servi: bool = False) -> dict:
    """La durée prévue des deux voies, d'après le compte du passage en place (`puits_cortexdb --compter`)."""
    c = couts(mesures, version, servi)
    documents = _documents(compte)
    remplaces = compte.get("remplaces", 0)
    # Un document dont seul le lot a changé n'est ni effacé ni reversé : quelques entités ou relations s'écrivent.
    # Un document sans lot dont le texte a changé (une vue) se reverse sans effacement.
    lot_seul, texte_seul = compte.get("lot_seul", 0), compte.get("texte_seul", 0)
    ecrits = remplaces - lot_seul + compte.get("ajoutes", 0)
    effacements = remplaces - lot_seul - texte_seul + 2 * compte.get("retires", 0)
    return {
        "documents": documents,
        "remplaces": remplaces,
        "ecrits": ecrits,
        "effacements": effacements,
        "en_place_s": round(
            documents * c["s_par_document_en_place"]
            + ecrits * c["s_par_ecrit_en_place"]
            + effacements * c["s_par_effacement"]
            + lot_seul * S_PAR_LOT_SEUL
        ),
        **({"lot_seul": lot_seul} if lot_seul else {}),
        **({"texte_seul": texte_seul} if texte_seul else {}),
        "complet_s": round(S_FIXE_COMPLET + documents * c["s_par_document"]),
        **({"par_nature": compte["par_nature"]} if compte.get("par_nature") else {}),
        **({"forme_d_avant": compte["forme_d_avant"]} if compte.get("forme_d_avant") else {}),
    }


def plan_complet(precedent: dict, mesures: dict, version: tuple[int, ...]) -> dict:
    """Le plan d'une reconstruction décidée sans comptage : ses documents sont ceux du cerveau précédent."""
    documents = _documents(precedent)
    if not documents:
        return {}
    return {
        "documents": documents,
        "complet_s": round(S_FIXE_COMPLET + documents * couts(mesures, version)["s_par_document"]),
    }


def mode_selon_le_plan(mode: str, raison: str, plan: dict, force: str | None) -> tuple[str, str]:
    """Le passage en place, sauf quand la reconstruction complète est prévue plus courte. Un passage en place forcé,
    ou une reconstruction déjà décidée pour un cas nommé (`mode_du_passage`), ne change pas."""
    if mode != "en_place" or force == "en_place":
        return mode, raison
    if plan["complet_s"] < plan["en_place_s"]:
        return "complet", f"en place prévu en {plan['en_place_s']} s, reconstruction en {plan['complet_s']} s"
    return mode, raison


def alerte_du_plan(plan: dict) -> str:
    """Le signal d'un passage qui remplacerait une grande part du cerveau : une version a peut-être changé l'empreinte
    de versements inchangés (newskit 0.1.85, 27.11.2026 : 3 307 documents sur 23 017, dont 3 288 au contenu égal)."""
    documents, remplaces = plan.get("documents", 0), plan.get("remplaces", 0)
    if not documents or remplaces / documents <= PART_REECRITE:
        return ""
    return (
        f"{remplaces} documents sur {documents} à remplacer ({100 * remplaces / documents:.0f} %) : si leurs fiches "
        "n'ont pas changé, une version a changé la forme du versement, à déclarer dans "
        "puits_cortexdb.FORMES_PRECEDENTES"
    )


def ecart_au_plan(prevu: float | None, fait: float) -> float | None:
    """L'écart de la durée faite à la prévue, en part de la prévue."""
    return round(fait / prevu - 1, 2) if prevu else None


def mesures_apres(
    mesures: dict, mode: str, compte: dict, duree: float, version: tuple[int, ...], servi: bool = False
) -> dict:
    """Les coûts du graphe après ce passage : une reconstruction mesure le coût d'un document ; un passage en place
    mesure le coût d'un document écrit quand il en écrit assez, sinon celui d'un document relu."""
    m = dict(mesures)
    c = couts(m, version, servi)
    if mode == "complet":
        if _documents(compte):
            m["s_par_document"] = round(max(0.0, duree - S_FIXE_COMPLET) / _documents(compte), 3)
        return m
    plan = plan_du_passage(compte, m, version, servi)
    reste = duree - plan["effacements"] * c["s_par_effacement"]
    relus = plan["documents"] * c["s_par_document_en_place"]
    if plan["ecrits"] >= ECRITS_POUR_MESURER:
        # Un passage plus court que sa relecture prévue ne mesure rien : un coût nul aveuglerait le plafond de la nuit
        # (28.11.2026 : 203 vues réécrites en 4 minutes avaient mis le coût d'un document écrit à 0 s).
        if reste > relus:
            m["s_par_ecrit_en_place"] = round((reste - relus) / plan["ecrits"], 3)
    elif plan["documents"]:
        m["s_par_document_servi" if servi else "s_par_document_en_place"] = round(
            max(0.0, reste - plan["ecrits"] * c["s_par_ecrit_en_place"]) / plan["documents"], 4
        )
    return m


def place_libre(dossier: Path) -> int:
    return shutil.disk_usage(dossier).free


def mode_selon_place(mode: str, raison: str, possible: str, cible: Path, libre: int) -> tuple[str, str]:
    """Une reconstruction complète sans la place de PLACE_COMPLETE fois l'ancien cerveau ne commence pas : le passage
    se fait en place quand il le peut (`possible`, le mode avant le compte des effacements), sinon il s'arrête avant
    d'écrire et l'ancien cerveau reste. Sans ancien cerveau, il ne demande rien."""
    if mode != "complet":
        return mode, raison
    ancien = sum(p.stat().st_size for p in (cible, Path(f"{cible}-wal")) if p.exists())
    besoin = PLACE_COMPLETE * ancien
    if libre >= besoin:
        return mode, raison
    manque = f"{libre / 1e9:.1f} Go libres pour {besoin / 1e9:.1f} Go"
    if possible == "en_place":
        return "en_place", f"reconstruction complète ({raison}) sans la place : {manque}"
    raise SystemExit(
        f"  place insuffisante pour une reconstruction complète ({raison}) : {manque} ; l'ancien cerveau est gardé"
    )


def cloner(source: Path, dest: Path) -> None:
    """Clone APFS (`cp -c`) du cerveau et de son WAL : aucune place tant qu'on n'écrit pas ; copie ordinaire ailleurs."""
    effacer(dest)
    for suffixe in ("", "-wal"):
        s_ = Path(str(source) + suffixe)
        if s_.exists():
            r = subprocess.run(["cp", "-c", str(s_), str(dest) + suffixe], capture_output=True)
            if r.returncode:
                subprocess.run(["cp", str(s_), str(dest) + suffixe], check=True)
    # Un cerveau publié avant le 20.11.2026 a perdu ses index CJK ; CortexDB les recrée vides et ne les remplit
    # qu'au-dessous de sa version de schéma. Vides, leur déclencheur casse la première réécriture (« malformed »,
    # 17.11.2026). Un cerveau qui a gardé ses index pleins ne repart pas de zéro : le remplissage rejoué coûte 80 à 100 s
    # d'ouverture pour un cerveau de 4,6 Go (mesure du 18.11.2026).
    if not index_cjk_vides(dest):
        return
    c = sqlite3.connect(dest)
    try:
        c.execute("PRAGMA user_version = 0")
        c.commit()
    finally:
        c.close()


def pages_libres(cerveau: Path) -> float:
    c = sqlite3.connect(cerveau)
    try:
        libres, total = c.execute("PRAGMA freelist_count").fetchone()[0], c.execute("PRAGMA page_count").fetchone()[0]
        return libres / total if total else 0.0
    finally:
        c.close()


def publier_en_place(neuf: Path, cible: Path, servi: bool = False) -> bool:
    """Le clone mis à jour remplace l'ancien par renommage ; compacté seulement au-delà de COMPACTER pages libres.
    Rend True s'il a été compacté. Un cerveau servi se pose à côté (`<g>.pret.db`), comme `publier`."""
    dest = cible.with_name(cible.stem + ".pret.db") if servi else cible
    if pages_libres(neuf) > COMPACTER:
        publier(neuf, cible, servi)
        return True
    effacer(Path(str(dest) + "-wal"))
    effacer(Path(str(dest) + "-shm"))
    os.replace(neuf, dest)
    effacer(neuf)
    return False


def engage_couche1(graphe: str) -> bool:
    """Le cerveau du graphe porte aussi le squelette et la structure des titres (K0) : `couche1: true` dans sa
    déclaration au registre. Environ +15 % par cerveau."""
    from newskit import config_sources as cfg  # noqa: PLC0415

    return bool(cfg.graphe_declare(graphe).get("couche1"))


CHAUFFE = 900  # secondes pour la première ouverture avec l'encodeur : l'index HNSW se reconstruit (un graphe d'éthique : 100 s)


def chemin_cerveau(graphe: str) -> Path:
    return DOSSIER / f"{graphe}.db"


# --- le calcul, en SQL sur des cerveaux arrêtés ------------------------------------------------------------------------


def _identifiant_court(ancien: str) -> str:
    """`chunk:<chemin>:<n>` d'un cerveau d'avant le 23.10.2026 → `chunk:<empreinte>:<n>` (puits_cortexdb.court)."""
    from newskit import puits_cortexdb as pc  # noqa: PLC0415

    tete, _, reste = ancien.partition(":")
    chemin, sep, n = reste.rpartition(":")
    return f"{tete}:{pc.court(chemin)}:{n}" if sep and chemin.startswith(("sources/", "pyramide/")) else ancien


def reprendre_vecteurs(neuf: Path, ancien: Path, octets: int) -> int:
    """Copie dans `neuf` le vecteur d'un morceau de même identifiant et de même texte, s'il est déjà encodé (`octets`).
    L'identifiant ancien se lit aussi sous sa forme courte : le passage aux identifiants courts ne réencode rien."""
    c = sqlite3.connect(neuf)
    c.execute("ATTACH ? AS a", (str(ancien),))
    c.create_function("court", 1, _identifiant_court, deterministic=True)
    c.execute(
        "CREATE TEMP TABLE repris AS SELECT court(id) AS id, content, vector FROM a.embeddings WHERE length(vector) = ?",
        (octets,),
    )
    c.execute("CREATE INDEX temp.repris_id ON repris(id)")
    n = c.execute(
        """UPDATE embeddings SET vector = (SELECT x.vector FROM repris x WHERE x.id = embeddings.id
                     AND x.content = embeddings.content LIMIT 1)
                     WHERE length(vector) != ? AND EXISTS (SELECT 1 FROM repris x WHERE x.id = embeddings.id
                     AND x.content = embeddings.content)""",
        (octets,),
    ).rowcount
    c.commit()
    c.close()
    return n


def garder_provenance(cerveau: Path, cote: Path) -> None:
    cote.unlink(missing_ok=True)
    c = sqlite3.connect(cerveau)
    c.execute("ATTACH ? AS c", (str(cote),))
    c.execute("CREATE TABLE c.provenance AS SELECT id, doc_id, metadata, acl FROM embeddings")
    c.commit()
    c.close()


def restaurer_provenance(cerveau: Path, cote: Path) -> int:
    c = sqlite3.connect(cerveau)
    c.execute("ATTACH ? AS c", (str(cote),))
    n = c.execute("""UPDATE embeddings SET doc_id = p.doc_id, metadata = p.metadata, acl = p.acl
                     FROM c.provenance p WHERE p.id = embeddings.id""").rowcount
    c.commit()
    c.close()
    return n


def controle(cerveau: Path, octets: int) -> dict:
    c = sqlite3.connect(cerveau)
    lignes, a_encoder, sans = c.execute(
        """SELECT count(*), coalesce(sum(length(vector) != ?), 0),
                                           coalesce(sum(doc_id IS NULL OR doc_id = ''), 0) FROM embeddings""",
        (octets,),
    ).fetchone()
    c.close()
    return {"lignes": lignes, "a_encoder": a_encoder, "sans_document": sans}


def reparer_jusqu_au_bout(reparer, restant, essais: int = 3) -> int:
    """Une réparation peut laisser des lots (échec passager de l'encodeur : 192 morceaux sur 105 719, un graphe d'éthique) ; on
    la relance tant que le reste diminue, au plus `essais` fois. Rend le total réencodé."""
    total, avant = reparer(), None
    for _ in range(essais - 1):
        r = restant()
        if r == 0 or (avant is not None and r >= avant):
            break
        avant = r
        total += reparer()
    return total


def publiable(c: dict) -> bool:
    return c["lignes"] > 0 and c["a_encoder"] == 0 and c["sans_document"] == 0


def elaguer_journal(cerveau: Path) -> int:
    """Vide le journal des changements comme PruneChanges : la dernière ligne reste (son seq n'est jamais redonné), la
    marque pruned_through suit. Un cerveau reconstruit à chaque passage n'en a pas l'usage (un graphe audio : 211 Mo sur 833,
    mesure identique sans lui, 23.10.2026). Les pages libérées servent aux vecteurs encodés ensuite."""
    c = sqlite3.connect(cerveau)
    try:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name = 'change_log'").fetchone():
            return 0
        (dernier,) = c.execute("SELECT max(seq) FROM change_log").fetchone()
        if dernier is None:
            return 0
        n = c.execute("DELETE FROM change_log WHERE seq < ?", (dernier,)).rowcount
        c.execute("UPDATE change_log_meta SET meta_value = ? WHERE meta_key = 'pruned_through'", (str(dernier - 1),))
        c.commit()
        return n
    finally:
        c.close()


def elaguer_historique(cerveau: Path) -> int:
    """Vide l'historique du graphe comme Purge (`vacuum_graph`, pkg/graph/temporal.go v2.141.0) : les versions closes
    (valid_to ou retracted_at posé), nœuds et arêtes ; rend leur nombre. Seules les lectures à une date (as_of,
    graph_diff, changes_since) le lisent, et ni Thalamus ni le moteur n'en servent ; un cerveau reconstruit à chaque
    passage n'en a pas l'usage (expertise du 29.10.2026 : 340 Mo sur 2 243 pour un graphe d'ingénierie). La place revient au
    compactage de la publication."""
    c = sqlite3.connect(cerveau)
    try:
        n = 0
        for table in ("graph_node_history", "graph_edge_history"):
            if c.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone():
                n += c.execute(f"DELETE FROM {table} WHERE COALESCE(retracted_at, valid_to) IS NOT NULL").rowcount
        c.commit()
        return n
    finally:
        c.close()


def sans_fusion_a_la_suppression(cerveau: Path) -> bool:
    """Coupe, dans l'index des noms de nœuds, la fusion de segments que FTS5 lance à chaque suppression (`deletemerge`
    à 0 ; le réglage vit dans le fichier, une connexion ouverte le relit). Effacer le graphe d'un document supprime une
    centaine de nœuds : la fusion écrivait un tiers du volume et prenait 62 % du calcul. Mesuré le 29.11.2026 au
    serveur, copie du cerveau d'ingénierie, 20 effacements : 231 Mo écrits et 15,7 à 40,3 s, puis 162 Mo et 3,1 à
    9,6 s ; même état final, mêmes réponses de l'index. Les fusions ordinaires des écritures restent. Rend vrai si le
    réglage est posé ; un cerveau sans cet index, ou un SQLite qui ne le lit pas, ne fait jamais échouer un passage."""
    if not cerveau.exists():  # sqlite3.connect créerait un fichier vide à la place du cerveau
        return False
    try:
        c = sqlite3.connect(cerveau, timeout=120)
        try:
            if ("deletemerge", 0) in c.execute("SELECT k, v FROM graph_node_folds_fts_config").fetchall():
                return True
            c.execute("INSERT INTO graph_node_folds_fts(graph_node_folds_fts, rank) VALUES('deletemerge', 0)")
            c.commit()
            return True
        finally:
            c.close()
    except sqlite3.Error as e:
        print(f"fusion à la suppression non coupée dans {cerveau.name} ({e})", file=sys.stderr, flush=True)
        return False


def compacter(source: Path, dest: Path) -> None:
    """VACUUM INTO : une seule copie compacte écrite, quand VACUUM en place en écrit deux (copie, puis journal)."""
    c = sqlite3.connect(source)
    try:
        c.execute("VACUUM INTO ?", (str(dest),))
    finally:
        c.close()


def servi(graphe: str) -> bool:
    """Un serveur permanent (serveur_cortexdb.py) tient ce cerveau ouvert : son fichier d'adresse nomme un processus vivant."""
    from newskit import lecture_cortexdb as lc  # noqa: PLC0415

    try:
        os.kill(int(json.loads(lc.fichier_adresse(graphe).read_text(encoding="utf-8"))["pid"]), 0)
    except PermissionError:
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def index_cjk_vides(cerveau: Path) -> bool:
    """Vrai si aucun index CJK du cerveau ne porte une ligne : retirés, ou recréés vides par CortexDB. Un index vide
    sous un cerveau qui a des morceaux casse la première réécriture ; seul un remplissage (`user_version` à 0) le
    répare."""
    c = sqlite3.connect(cerveau)
    try:
        tables = c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE '%\\_cjk' ESCAPE '\\' "
            "AND sql LIKE 'CREATE VIRTUAL TABLE%'"
        ).fetchall()
        return not any(c.execute(f'SELECT 1 FROM "{nom}_docsize" LIMIT 1').fetchone() for (nom,) in tables)
    finally:
        c.close()


def publier(neuf: Path, cible: Path, servi: bool = False) -> None:
    """Remplace l'ancien cerveau par le neuf, complet, compacté. L'ancien s'efface d'abord (le neuf,
    complet, le remplace déjà) : la place de pointe est le neuf et sa copie compacte. Un compactage qui échoue (disque
    plein) publie le neuf tel quel. Un cerveau `servi` ne s'efface pas sous son serveur : le neuf se publie à côté
    (`<g>.pret.db`), que le gardien de serveur_cortexdb met en place. Les index CJK, en trigrammes, restent : CortexDB
    y compte les termes d'une question pour son seuil de mots-clés, en toute écriture (0,65 s par question sans eux
    sur un cerveau de 270 000 morceaux, 0,08 s avec), et un cerveau qui reçoit des écritures là où il est servi en a
    besoin pleins. Ils pèsent 8 % du fichier."""
    a_cote = cible.with_name(cible.stem + ".pret.db")
    effacer(a_cote)
    if servi:
        cible = a_cote
    effacer(cible)
    try:
        compacter(neuf, cible)
    except sqlite3.Error:
        effacer(cible)
        os.replace(neuf, cible)
    effacer(neuf)


# --- les processus : serveur CortexDB, encodeur local -------------------------------------------------------------------


def port_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def attendre_port(port: int, delai: float = 60, processus: subprocess.Popen | None = None) -> None:
    """Attend que le port réponde. Avec `processus`, un serveur mort avant d'ouvrir arrête l'attente tout de suite
    (28.11.2026 : un cortexdb-grpc sorti en cinq secondes a été attendu 900 s, sa place prise à l'aiguilleur)."""
    fin = time.time() + delai
    while time.time() < fin:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        if processus is not None and processus.poll() is not None:
            raise RuntimeError(f"serveur mort, code {processus.poll()}, avant d'ouvrir le port {port}")
        time.sleep(0.3)
    raise RuntimeError(f"port {port} jamais ouvert")


class Serveur:
    """cortexdb-grpc sur un cerveau, le temps d'un bloc `with` ; arrêté proprement (le WAL est vidé à la sortie)."""

    def __init__(self, cerveau: Path, journal: Path, encodeur_url: str | None = None, dim: int = 0, delai: float = 60):
        self.port, self.jeton, self.delai = port_libre(), secrets.token_hex(8), delai
        # La construction garde l'index des vecteurs par défaut : sous CORTEXDB_VECTOR_INDEX=binary, le moteur ne
        # remplace pas les vecteurs d'attente (64 dimensions) par ceux de l'encodeur (témoin rouge, 29.11.2026).
        self.env = {
            **{k: v for k, v in os.environ.items() if k not in ("CORTEXDB_VECTOR_INDEX", "CORTEXDB_BINARY_OVERSAMPLE")},
            "CORTEXDB_PATH": str(cerveau),
            "CORTEXDB_GRPC_TOKEN": self.jeton,
            "CORTEXDB_GRPC_ADDR": f"127.0.0.1:{self.port}",
        }
        if encodeur_url:
            self.env.update(
                {
                    "OPENAI_BASE_URL": encodeur_url,
                    "OPENAI_API_KEY": "local",
                    "CORTEXDB_EMBED_MODEL": "local",
                    "CORTEXDB_EMBED_DIM": str(dim),
                }
            )
        self.journal = journal

    def __enter__(self):
        self.p = subprocess.Popen([str(BINAIRE)], env=self.env, stdout=self.journal.open("a"), stderr=subprocess.STDOUT)
        attendre_port(self.port, self.delai, self.p)
        return self

    def __exit__(self, *_):
        self.p.terminate()
        self.p.wait(timeout=max(60, self.delai))

    @property
    def adresse(self) -> str:
        return f"127.0.0.1:{self.port}"


class Encodeur:
    """embeddings_locaux.py : l'encodeur du graphe derrière /v1/embeddings ; lit son nom et sa dimension."""

    def __init__(self, graphe: str, journal: Path):
        self.graphe, self.port, self.journal = graphe, port_libre(), journal

    def __enter__(self):
        self.journal.write_text("")
        self.p = subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(CODE / "embeddings_locaux.py"),
                "--graphe",
                self.graphe,
                "--port",
                str(self.port),
                # Un texte déjà encodé ne se recalcule pas ; le cerveau servi sème la mémoire à la première fois.
                "--memoire",
                str(DOSSIER / f"{self.graphe}.vecteurs.db"),
                "--semer",
                str(DOSSIER / f"{self.graphe}.db"),
            ],
            stdout=self.journal.open("a"),
            stderr=subprocess.STDOUT,
        )
        fin = time.time() + 300
        while time.time() < fin:
            ligne = next((l for l in self.journal.read_text().splitlines() if l.startswith("encodeur ")), "")
            if ligne:  # « encodeur local:TextEmbedding, dimension 384, http://… »
                self.nom = ligne.split(",")[0].removeprefix("encodeur ").strip()
                self.dim = int(ligne.split("dimension ")[1].split(",")[0])
                attendre_port(self.port)
                return self
            if self.p.poll() is not None:
                raise RuntimeError(f"encodeur arrêté : {self.journal.read_text()[-500:]}")
            time.sleep(0.5)
        raise RuntimeError("encodeur jamais prêt")

    def __exit__(self, *_):
        self.p.terminate()
        self.p.wait(timeout=60)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


def env_du_client() -> dict:
    """L'environnement du Python du client (venv du pilote, qui n'a que cortexdb_client) : PYTHONPATH porte un dossier
    où ne vit qu'un lien vers le paquet Newskit installé. Du 08.11 au 13.11.2026, le versement mourait chaque nuit sur
    « No module named 'newskit' » et le cerveau publié restait celui du 7 novembre. Le dossier des paquets du poste
    n'est pas ouvert au client : ses grpcio et protobuf masqueraient ceux du client."""
    lien = CHEMIN_CLIENT / "newskit"
    CHEMIN_CLIENT.mkdir(parents=True, exist_ok=True)
    if lien.is_symlink() and lien.resolve() != CODE:
        lien.unlink()
    if not lien.exists():
        lien.symlink_to(CODE, target_is_directory=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(CHEMIN_CLIENT), *[p for p in [env.get("PYTHONPATH")] if p]])
    return env


def lancer_client(args: list[str]) -> subprocess.CompletedProcess:
    """Un script de Newskit sous le Python du client (le versement)."""
    return subprocess.run(args, capture_output=True, text=True, timeout=6 * 3600, env=env_du_client())


def appeler_outil(serveur: Serveur, nom: str, args: dict) -> dict:
    code = (
        "import json, sys\nfrom cortexdb_client import CortexClient, proto\n"
        "a, j, n, x = sys.argv[1:5]\n"
        "with CortexClient.connect(a, token=j) as c:\n"
        "    print(c.tools.CallTool(proto.CallToolRequest(name=n, args_json=x)).result_json)\n"
    )
    r = subprocess.run(
        [str(PYTHON_CLIENT), "-c", code, serveur.adresse, serveur.jeton, nom, json.dumps(args)],
        capture_output=True,
        text=True,
        timeout=6 * 3600,
        env=env_du_client(),
    )
    if r.returncode:
        raise RuntimeError(f"{nom} : {r.stderr[-500:]}")
    return json.loads(r.stdout or "{}")


def elaguer_historique_servi(vivant) -> int | None:
    """L'entretien d'un cerveau que le serveur tient ouvert : les versions closes de l'historique du graphe s'effacent
    par le serveur (`vacuum_graph`, la même purge qu'`elaguer_historique` sur un fichier fermé). Rend le nombre de
    lignes effacées, None si le serveur a refusé : le passage reste bon, le bilan le dit. Le journal des changements,
    lui, est tenu par le serveur ouvert (7 jours ou 500 000 lignes au plus, élagué chaque heure)."""
    try:
        r = appeler_outil(vivant, "vacuum_graph", {"before": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    except Exception as e:  # noqa: BLE001 — l'entretien ne défait pas un passage écrit
        print(f"  historique non élagué : {str(e)[-300:]}", file=sys.stderr)
        return None
    return sum(int(r.get(k) or 0) for k in ("nodes", "edges", "triples"))


def cles_tenues(graphe: str) -> dict | None:
    """Les clés stables des tables, tenues après le passage (`graphe_cerveau.tenir_les_cles`) ; None et une ligne
    d'erreur si elles ne s'écrivent pas : l'entretien ne défait pas un passage écrit."""
    from newskit import graphe_cerveau  # noqa: PLC0415

    try:
        return graphe_cerveau.tenir_les_cles(graphe)
    except Exception as e:  # noqa: BLE001
        print(f"  clés des tables non tenues : {type(e).__name__} {str(e)[:300]}", file=sys.stderr)
        return None


def effacer(cerveau: Path) -> None:
    for suffixe in ("", "-wal", "-shm"):
        Path(str(cerveau) + suffixe).unlink(missing_ok=True)


# --- un passage --------------------------------------------------------------------------------------------------------


def _publier_du_graphe(graphe: str, neuf: Path, cible: Path) -> None:
    publier(neuf, cible, servi=servi(graphe))


def _publier_en_place_du_graphe(graphe: str, neuf: Path, cible: Path) -> bool:
    return publier_en_place(neuf, cible, servi=servi(graphe))


def options_du_versement(graphe: str, base: Path, couche1: bool = False) -> list[str]:
    """Les options de puits_cortexdb.py pour ce graphe : la pyramide si elle existe, la couche 1 s'il y est engagé ou
    si cette construction la force (`--couche1`, une mesure sans engager le graphe : K2 du projet d'alignement), et
    avec elle les vues du graphe (carte, sommets, relations : K4), que kg-mcp servait aux mêmes graphes."""
    return [
        "--temoins",
        str(DOSSIER / f"{graphe}.temoins.json"),
        "--parties",
        str(DOSSIER / f"{graphe}.parties.db"),
        *(["--pyramide"] if (base / "synthese" / "notions.json").exists() else []),
        *(["--couche1", "--vues", str(DOSSIER / f"{graphe}.vues.json")] if couche1 or engage_couche1(graphe) else []),
    ]


def ecrire_vues(graphe: str, chemin: Path) -> None:
    """Les vues du graphe (K4 : carte, sommets, relations), calculées ici, où networkx est là ; le puits, qui tourne dans
    le Python du pilote, ne fait que les verser. Elles se calculent sur le cerveau d'avant le passage (K3, 27.11.2026 :
    le cerveau est le graphe) ; sans cerveau, aucune vue."""
    from newskit import config_sources as cfg  # noqa: PLC0415
    from newskit import graphe_cerveau as gc  # noqa: PLC0415
    from newskit import puits_cortexdb as pc  # noqa: PLC0415

    vues = []
    if chemin_cerveau(graphe).exists():
        carte = Path(cfg.chemins_du_graphe(graphe)["carte"])
        vues = pc.vues_du_graphe(gc.charger(graphe), carte.read_text(encoding="utf-8") if carte.exists() else None)
    chemin.write_text(json.dumps(vues, ensure_ascii=False), encoding="utf-8")


def cerveaux_a_reprendre(reprendre_de: list[Path], cible: Path | None, precedent: dict, encodeur: str) -> list[Path]:
    """Les cerveaux dont les vecteurs se reprennent : ceux nommés, s'ils sont encodés par le même encodeur (leur bilan
    <cerveau>.json le dit) ; sinon l'ancien cerveau du graphe, s'il l'était. Un cerveau d'un autre encodeur n'est jamais
    repris : ses vecteurs sont d'un autre espace (GV7, 2 novembre 2026 : un graphe fusionné, un graphe à encodeur affiné)."""

    def encode_par(p: Path) -> str | None:
        try:
            return json.loads(p.with_suffix(".json").read_text(encoding="utf-8")).get("encodeur")
        except (OSError, ValueError):
            return None

    if reprendre_de:
        # Un nom sans chemin ni suffixe est celui d'un graphe : son cerveau (GV7, 2 novembre 2026 : `--reprendre-de
        # <graphe>` ne trouvait rien et tout se réencodait en silence). Un cerveau nommé absent arrête tout.
        chemins = [DOSSIER / f"{p}.db" if p.parent == Path(".") and not p.suffix else p for p in reprendre_de]
        absents = [str(p) for p in chemins if not p.exists()]
        if absents:
            raise SystemExit(f"  --reprendre-de : cerveau absent : {', '.join(absents)}")
        return [p for p in chemins if encode_par(p) == encodeur]
    return [cible] if cible is not None and cible.exists() and precedent.get("encodeur") == encodeur else []


def attendre_encodeur(graphe: str, delai: int = 3 * 3600, pas: int = 60) -> int:
    """Attend qu'un essai d'encodeur du graphe finisse (cache/encodeur/<graphe>/en_cours, posé par qui l'entraîne ou
    l'évalue), au plus `delai` secondes : le cerveau se reconstruit une fois, avec l'encodeur gagnant (GV7, mainteneur,
    2 novembre 2026). Rend les secondes attendues."""
    marque, attendu = RACINE / "cache" / "encodeur" / graphe / "en_cours", 0
    while marque.exists() and attendu < delai:
        time.sleep(pas)
        attendu += pas
    return attendu


@contextlib.contextmanager
def verrou_du_cerveau(graphe: str, attendre: bool = True):
    """Un seul écrivain du cerveau servi à la fois : une construction, ou le passage continu (`cerveau_continu`). La
    construction part d'une copie du cerveau servi ; une écriture faite pendant qu'elle tourne serait perdue. Rend
    vrai une fois le verrou pris ; faux, sans attendre, si un autre le tient et que `attendre` est faux."""
    import fcntl  # noqa: PLC0415

    DOSSIER.mkdir(parents=True, exist_ok=True)
    with open(DOSSIER / f"{graphe}.verrou", "a", encoding="utf-8") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if attendre else fcntl.LOCK_NB))
        except OSError:
            yield False
            return
        yield True


def remplaces_du_jour(graphe: str, releve_neuf: dict[str, str]) -> tuple[int, int]:
    """Le contrôle de la nuit face au passage continu : (documents versés le jour dont l'empreinte a changé ou qui ont
    quitté le cerveau, documents versés le jour). La liste du jour (`cerveau_continu.du_jour`) repart de zéro."""
    p = DOSSIER / f"{graphe}.continu.jour.json"
    try:
        jour = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0, 0
    p.unlink()
    return sum(1 for ident, h in jour.items() if releve_neuf.get(ident) != h), len(jour)


COMPTES_DU_VERSEMENT = ("inchanges", "migres", "remplaces", "ajoutes", "retires", "alias_fondus", "alias_refuses")


def comptes_du_versement(versement: dict) -> dict:
    """Ce que le versement a fait aux documents et aux entités, pour le bilan de la construction."""
    return {k: versement.get(k, 0) for k in COMPTES_DU_VERSEMENT}


def a_change(mode: str, versement: dict) -> bool:
    """Le cerveau n'est plus celui d'avant le passage : un document écrit ou retiré, ou un alias fondu (la fusion
    retire des nœuds de l'index des vecteurs). Il se rouvre alors une fois avec l'encodeur avant d'être publié."""
    return mode == "complet" or any(versement.get(k) for k in ("remplaces", "ajoutes", "retires", "alias_fondus"))


def meme_document(ancien: dict | None, document: dict, derivees: tuple[str, ...]) -> bool:
    """Le cerveau tient-il déjà ce document : même titre, même texte, mêmes métadonnées hors grandeurs dérivées ?
    `ancien` : la ligne de la table `documents` (title, content, metadata en JSON), None si elle manque."""
    if ancien is None:
        return False
    try:
        meta = json.loads(ancien.get("metadata") or "{}")
    except ValueError:
        return False
    attendues = {k: x for k, x in (document.get("metadata") or {}).items() if k not in derivees}
    return (
        (ancien.get("title") or "") == (document.get("title") or "")
        and (ancien.get("content") or "") == (document.get("content") or "")
        and all(meta.get(k) == x for k, x in attendues.items())
    )


def aligner_releve(graphe: str, ecrire: bool = True) -> dict:
    """Le relevé rejoint ce que le cerveau tient déjà, sans rien y écrire (Lauro, 28.11.2026) : une synthèse dont
    l'empreinte du relevé diffère de celle du jour, mais dont le document du cerveau a le même titre, le même texte et
    les mêmes métadonnées hors grandeurs dérivées, prend au relevé son empreinte du jour. Le passage suivant ne la
    réécrit pas. Les fiches ne sont pas alignées : leurs entités et leurs relations ne se comparent pas ici."""
    from newskit import config_sources as cfg  # noqa: PLC0415
    from newskit import puits_cortexdb as pc  # noqa: PLC0415

    p_emp, cible = DOSSIER / f"{graphe}.empreintes.json", chemin_cerveau(graphe)
    notions_p = cfg.chemins_du_graphe(graphe)["base"] / "synthese" / "notions.json"
    bilan = {"graphe": graphe, "syntheses": 0, "deja": 0, "alignees": 0, "a_reecrire": 0, "absentes_du_releve": 0}
    if not (p_emp.exists() and cible.exists() and notions_p.exists()):
        return bilan
    relayee = pc.relayeur(cfg.charger_droits_auteurs())
    with verrou_du_cerveau(graphe):  # le passage continu n'écrit pas le relevé pendant ce temps
        releve = json.loads(p_emp.read_text(encoding="utf-8"))
        c = sqlite3.connect(f"file:{cible}?mode=ro", uri=True, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            for cid, notion in json.loads(notions_p.read_text(encoding="utf-8"))["notions"].items():
                v = pc.synthese_vers_cortexdb(cid, notion, relayee)
                if not v:
                    continue
                bilan["syntheses"] += 1
                ident, h = v["document"]["document_id"], pc.empreinte(v)
                if ident not in releve:
                    bilan["absentes_du_releve"] += 1
                elif pc.juger(releve[ident], v)[0] != "remplaces":
                    bilan["deja"] += 1
                else:
                    ligne = c.execute(
                        "SELECT title, content, metadata FROM documents WHERE id = ?", (ident,)
                    ).fetchone()
                    if meme_document(dict(ligne) if ligne else None, v["document"], pc.DERIVEES):
                        releve[ident] = h
                        bilan["alignees"] += 1
                    else:
                        bilan["a_reecrire"] += 1
        finally:
            c.close()
        if ecrire and bilan["alignees"]:
            tmp = p_emp.with_name(p_emp.name + ".tmp")
            tmp.write_text(json.dumps(releve, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p_emp)
    return bilan


def ecriture_servie(graphe: str) -> tuple[str, str] | None:
    """(adresse, clé d'écriture) du serveur qui tient ouvert le cerveau d'un graphe continu, sinon rien. Avec elle, le
    passage de la nuit écrit dans le cerveau servi, comme le passage continu (Lauro, 28.11.2026, voie 2 : un seul
    écrivain) : ni copie, ni ouverture d'un second serveur, ni publication."""
    from newskit import config_sources as cfg  # noqa: PLC0415
    from newskit import lecture_cortexdb as lc  # noqa: PLC0415

    if not (cfg.cerveau_continu(graphe) and servi(graphe)):
        return None
    return lc.lire_adresse_ecriture(lc.fichier_adresse(graphe))


class PassageRefuse(SystemExit):
    """Un passage que le plafond refuse avant d'écrire : l'ancien cerveau reste servi (Lauro, 28.11.2026 : « je ne veux
    plus jamais voir ce genre d'erreur », après une reconstruction de 4 h choisie seule par la routine)."""


def refus_du_plafond(
    graphe: str, mode: str, raison: str, force: str | None, prevu: int | None, plafond: int | None
) -> str:
    """La raison de refuser ce passage, vide s'il part. Sous un plafond, jamais de reconstruction complète choisie
    seule (elle se lance à la main, `--complet`), ni de passage prévu plus long que le plafond."""
    if plafond is None:
        return ""
    if mode == "complet" and force != "complet":
        quoi = f"reconstruction complète ({raison or 'sans raison'}{f', prévue en {prevu} s' if prevu else ''})"
        option = "--complet"
    elif prevu is not None and prevu > plafond:
        quoi = f"passage prévu en {prevu} s, au-dessus du plafond de {plafond} s"
        # La commande donnée refait le passage refusé, dans sa voie : un passage en place trop long ne devient pas
        # une reconstruction (28.11.2026 : le message disait --complet dans tous les cas).
        option = "--complet" if mode == "complet" else f"--plafond {prevu + prevu // 2}"
    else:
        return ""
    return (
        f"  {graphe} : refusé avant d'écrire, {quoi} ; l'ancien cerveau reste servi. Après accord : "
        f"python3 -m newskit.cerveau_cortexdb --graphe {graphe} {option}"
    )


def construire(
    graphe: str,
    reprendre_de: list[Path] | None = None,
    couche1: bool = False,
    force: str | None = None,
    plafond: int | None = None,
    compter: bool = False,
) -> dict:
    from newskit import config_sources as cfg  # noqa: PLC0415

    if cfg.cerveau_continu(graphe) and chemin_cerveau(graphe).exists() and not servi(graphe):
        # Sans serveur, la construction remplacerait le fichier sur place, à côté de ce que le service rouvrira.
        raise RuntimeError(
            f"cerveau continu de {graphe} : aucun serveur ne le tient ouvert, la construction s'arrête ; "
            "relancer le service du cerveau, puis la routine"
        )
    attendu = attendre_encodeur(graphe)
    if attendu:
        print(f"  {graphe} : {attendu} s d'attente d'un essai d'encodeur", file=sys.stderr)
    with verrou_du_cerveau(graphe):  # du clone à la publication ; un passage continu en cours finit d'abord
        return _construire(graphe, reprendre_de, couche1, force, plafond, **({"compter": True} if compter else {}))


def _construire(
    graphe: str,
    reprendre_de: list[Path] | None,
    couche1: bool,
    force: str | None,
    plafond: int | None = None,
    compter: bool = False,
) -> dict:
    from newskit import config_sources as cfg  # noqa: PLC0415

    DOSSIER.mkdir(parents=True, exist_ok=True)
    cible, neuf, cote = chemin_cerveau(graphe), DOSSIER / f"{graphe}.neuf.db", DOSSIER / f"{graphe}.provenance.db"
    journal, p_bilan = DOSSIER / f"{graphe}.log", DOSSIER / f"{graphe}.json"
    precedent = json.loads(p_bilan.read_text(encoding="utf-8")) if p_bilan.exists() else {}
    p_emp, neuf_emp = DOSSIER / f"{graphe}.empreintes.json", DOSSIER / f"{graphe}.neuf.empreintes.json"
    version = version_binaire()
    mode, raison = mode_du_passage(cible, p_emp, version, force)
    if mode == "en_place" and precedent.get("couche1", False) != bool(couche1 or engage_couche1(graphe)):
        if force == "en_place":
            raise SystemExit("  en place impossible : la couche 1 a changé")
        mode, raison = "complet", "la couche 1 a changé"
    possible = mode  # en place, ou complet sans recours
    ecriture = ecriture_servie(graphe) if mode == "en_place" else None
    t0 = time.time()
    mesures = precedent.get("mesures") or {}
    plan = plan_complet(precedent, mesures, version) if mode == "complet" else {}
    options = options_du_versement(graphe, cfg.chemins_du_graphe(graphe)["base"], couche1)
    if "--vues" in options:
        ecrire_vues(graphe, Path(options[options.index("--vues") + 1]))
    puits = [str(PYTHON_CLIENT), str(CODE / "puits_cortexdb.py"), "--graphe", graphe]
    if mode == "en_place" and force != "en_place":
        r = lancer_client([*puits, *options, "--empreintes-avant", str(p_emp), "--compter"])
        if r.returncode:
            raise RuntimeError(f"comptage : {(r.stdout + r.stderr)[-800:]}")
        plan = plan_du_passage(json.loads(r.stdout.strip().splitlines()[-1]), mesures, version, bool(ecriture))
        # Sous un plafond (la nuit), le plan ne choisit jamais seul la reconstruction, même prévue plus courte : le
        # passage reste en place, et c'est sa durée prévue que le plafond juge (témoin du 28.11.2026 : un petit graphe
        # refusé pour 320 s contre 478 s).
        mode, raison = mode_selon_le_plan(mode, raison, plan, "en_place" if plafond is not None else force)
    mode, raison = mode_selon_place(mode, raison, possible, cible, place_libre(DOSSIER))
    prevu = plan.get("en_place_s" if mode == "en_place" else "complet_s")
    print(
        f"  {graphe} : {'en place' if mode == 'en_place' else 'reconstruction complète'}{f' ({raison})' if raison else ''}"
        + (f", prévu{'' if mode == 'en_place' else 'e'} en {prevu} s" if prevu is not None else "")
        + (f" (reconstruction complète : {plan['complet_s']} s)" if mode == "en_place" and prevu is not None else ""),
        file=sys.stderr,
    )
    alerte = alerte_du_plan(plan)
    if alerte:
        print(f"  {graphe} : {alerte}", file=sys.stderr)
    refus = refus_du_plafond(graphe, mode, raison, force, prevu, plafond)
    if compter:  # le plan seul : rien n'est écrit, ni au cerveau ni au relevé
        return {"graphe": graphe, "mode": mode, "raison": raison, "prevu_s": prevu, "refus": refus, "plan": plan}
    if refus:
        raise PassageRefuse(refus)
    if mode == "en_place" and ecriture:
        return _dans_le_servi(
            graphe, ecriture, [*puits, *options], p_emp, p_bilan, precedent, plan, prevu, mesures, raison, couche1, t0
        )
    effacer(neuf)
    if mode == "en_place":
        cloner(cible, neuf)
    options += [
        "--empreintes-apres",
        str(neuf_emp),
        *(["--empreintes-avant", str(p_emp)] if mode == "en_place" else []),
    ]

    def verser_dans(s: Serveur):
        return lancer_client([*puits, "--adresse", s.adresse, "--jeton", s.jeton, *options])

    if mode == "en_place":
        # En place, l'encodeur sert dès le versement : sans lui, CortexDB remplit un document neuf de vecteurs lexicaux
        # à la dimension du cerveau, que `controle` prend pour encodés (banc B15 du 03.11.2026 : 20 morceaux sur 16 126).
        with (
            Encodeur(graphe, DOSSIER / f"{graphe}.encodeur.log") as e0,
            Serveur(neuf, journal, e0.url, e0.dim, delai=CHAUFFE) as s,
        ):
            r = verser_dans(s)
    else:
        with Serveur(neuf, journal) as s:
            r = verser_dans(s)
    if r.returncode:
        raise RuntimeError(f"versement : {(r.stdout + r.stderr)[-800:]}")
    versement = json.loads(r.stdout.strip().splitlines()[-1])
    journal_elague = elaguer_journal(neuf)
    sans_fusion_a_la_suppression(neuf)  # un cerveau neuf ne l'a pas ; une copie du servi le garde
    with Encodeur(graphe, DOSSIER / f"{graphe}.encodeur.log") as e:
        octets = 4 * e.dim + 4
        if mode == "en_place" and precedent.get("encodeur") != e.nom:
            raise RuntimeError(
                f"en place : l'encodeur a changé ({precedent.get('encodeur')} → {e.nom}), reconstruire avec --complet"
            )
        repris = (
            0
            if mode == "en_place"
            else sum(
                reprendre_vecteurs(neuf, p, octets)
                for p in cerveaux_a_reprendre(reprendre_de or [], cible, precedent, e.nom)
            )
        )
        avant = controle(neuf, octets)
        encodes = 0
        change = a_change(mode, versement)
        if avant["a_encoder"]:
            if mode == "complet":
                garder_provenance(neuf, cote)
            # Les vecteurs repris reconstruisent l'index HNSW avant que le port s'ouvre (un graphe d'éthique, 24.10.2026 : 84 s).
            with Serveur(neuf, journal, e.url, e.dim, delai=CHAUFFE) as s:
                encodes = reparer_jusqu_au_bout(
                    lambda: int(
                        appeler_outil(s, "vector_dimension_repair", {"dry_run": False, "batch_size": 64})
                        .get("repair", {})
                        .get("reembedded")
                        or 0
                    ),
                    lambda: controle(neuf, octets)["a_encoder"],
                )
            if mode == "complet":
                restaurer_provenance(neuf, cote)
                cote.unlink(missing_ok=True)
        fin = controle(neuf, octets)
        # Une ouverture avec l'encodeur : l'index HNSW se reconstruit des vrais vecteurs et son instantané s'écrit à la
        # fermeture ; sinon la première ouverture servie le refait (un graphe d'éthique : 100 s) et le cerveau publié grossit après.
        if publiable(fin) and change:
            with Serveur(neuf, journal, e.url, e.dim, delai=CHAUFFE):
                pass
        nom, dim = e.nom, e.dim
    historique_elague = elaguer_historique(neuf)  # après la dernière ouverture : plus rien n'écrit le cerveau
    bilan = {
        "graphe": graphe,
        "quand": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "raison": raison,
        "version": ".".join(map(str, version_binaire())),
        "couche1": bool(couche1 or engage_couche1(graphe)),
        "encodeur": nom,
        "dimension": dim,
        "lots": versement.get("verses"),
        "syntheses": versement.get("syntheses", 0),
        **fin,
        **comptes_du_versement(versement),
        "vecteurs_repris": repris,
        "vecteurs_encodes": encodes,
        "journal_elague": journal_elague,
        "historique_elague": historique_elague,
        "duree_s": round(time.time() - t0, 1),
    }
    bilan.update(
        plan=plan,
        prevu_s=prevu,
        ecart_au_plan=ecart_au_plan(prevu, bilan["duree_s"]),
        mesures=mesures_apres(mesures, mode, versement, bilan["duree_s"], version),
    )
    if (bilan["ecart_au_plan"] or 0) > DEPASSEMENT:
        print(
            f"  {graphe} : contrôle : {bilan['duree_s']:.0f} s pour {prevu} s prévues "
            f"(+{100 * bilan['ecart_au_plan']:.0f} %)",
            file=sys.stderr,
        )
    if not publiable(fin):
        bilan["publie"] = False
        print(json.dumps(bilan, ensure_ascii=False))
        raise RuntimeError(f"cerveau incomplet, l'ancien est gardé : {fin}")
    if mode == "en_place":
        bilan["compacte"] = _publier_en_place_du_graphe(graphe, neuf, cible)
    else:
        _publier_du_graphe(graphe, neuf, cible)
    if cfg.cerveau_continu(graphe):
        bilan["remplaces_du_jour"], bilan["verses_du_jour"] = remplaces_du_jour(
            graphe, json.loads(neuf_emp.read_text(encoding="utf-8"))
        )
    os.replace(neuf_emp, p_emp)
    bilan["octets"] = cible.stat().st_size
    bilan["publie"] = True
    p_bilan.write_text(json.dumps(bilan, ensure_ascii=False, indent=1), encoding="utf-8")
    return bilan


def _dans_le_servi(
    graphe: str,
    ecriture: tuple[str, str],
    puits: list[str],
    p_emp: Path,
    p_bilan: Path,
    precedent: dict,
    plan: dict,
    prevu: int | None,
    mesures: dict,
    raison: str,
    couche1: bool,
    t0: float,
) -> dict:
    """Le passage de la nuit dans le cerveau servi : le puits écrit par la clé d'écriture du serveur vivant, le relevé
    suit chaque écriture (`--releve`). Rien n'est copié, ouvert ni publié. Le contrôle des vecteurs se lit ensuite dans
    le cerveau ; des morceaux à encoder se réparent par le même serveur, qui efface aussi les versions closes de
    l'historique (`elaguer_historique_servi`) et tient lui-même son journal des changements."""
    from newskit import config_sources as cfg  # noqa: PLC0415

    adresse, jeton = ecriture
    cible, version = chemin_cerveau(graphe), version_binaire()
    sans_fusion_a_la_suppression(cible)  # avant les effacements du passage ; rien ne s'écrit s'il y est déjà
    phases, t = {"comptage_s": round(time.time() - t0, 1)}, time.time()  # où part le temps, phase par phase
    r = lancer_client(
        [*puits, "--adresse", adresse, "--jeton", jeton, "--empreintes-avant", str(p_emp), "--releve", str(p_emp)]
    )
    phases["versement_s"], t = round(time.time() - t, 1), time.time()
    if r.returncode:
        raise RuntimeError(f"versement dans le cerveau servi : {(r.stdout + r.stderr)[-800:]}")
    versement = json.loads(r.stdout.strip().splitlines()[-1])
    octets = 4 * int(precedent["dimension"]) + 4
    fin, encodes = controle(cible, octets), 0
    vivant = SimpleNamespace(adresse=adresse, jeton=jeton)
    if fin["a_encoder"]:
        encodes = reparer_jusqu_au_bout(
            lambda: int(
                appeler_outil(vivant, "vector_dimension_repair", {"dry_run": False, "batch_size": 64})
                .get("repair", {})
                .get("reembedded")
                or 0
            ),
            lambda: controle(cible, octets)["a_encoder"],
        )
        fin = controle(cible, octets)
    bilan = {
        "graphe": graphe,
        "quand": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "en_place",
        "ecrit_dans": "cerveau servi",
        "raison": raison,
        "version": ".".join(map(str, version)),
        "couche1": bool(couche1 or engage_couche1(graphe)),
        "encodeur": precedent.get("encodeur"),
        "dimension": precedent.get("dimension"),
        "lots": versement.get("verses"),
        "syntheses": versement.get("syntheses", 0),
        **fin,
        **comptes_du_versement(versement),
        **({"forme_d_avant": versement["forme_d_avant"]} if versement.get("forme_d_avant") else {}),
        "sans_lecture": versement.get("sans_lecture", 0),  # fiches tenues par leurs témoins de fichiers
        "vecteurs_repris": 0,
        "vecteurs_encodes": encodes,
        "duree_s": round(time.time() - t0, 1),
    }
    passage_s = bilan["duree_s"]  # le plan et la mesure du passage ne comptent pas l'entretien qui suit
    phases["controle_s"], t = round(time.time() - t, 1), time.time()
    bilan["historique_elague"] = elaguer_historique_servi(vivant)
    bilan["cles"] = cles_tenues(graphe)
    phases["entretien_s"] = round(time.time() - t, 1)
    bilan["duree_s"] = round(time.time() - t0, 1)
    bilan.update(
        phases=phases,
        plan=plan,
        prevu_s=prevu,
        ecart_au_plan=ecart_au_plan(prevu, passage_s),
        mesures=mesures_apres(mesures, "en_place", versement, passage_s, version, servi=True),
    )
    if (bilan["ecart_au_plan"] or 0) > DEPASSEMENT:
        print(
            f"  {graphe} : contrôle : {passage_s:.0f} s pour {prevu} s prévues "
            f"(+{100 * bilan['ecart_au_plan']:.0f} %) ; phases : {phases}",
            file=sys.stderr,
        )
    if cfg.cerveau_continu(graphe):
        bilan["remplaces_du_jour"], bilan["verses_du_jour"] = remplaces_du_jour(
            graphe, json.loads(p_emp.read_text(encoding="utf-8"))
        )
    bilan["octets"] = cible.stat().st_size
    bilan["publie"] = publiable(fin)
    p_bilan.write_text(json.dumps(bilan, ensure_ascii=False, indent=1), encoding="utf-8")
    if not publiable(fin):
        print(json.dumps(bilan, ensure_ascii=False))
        raise RuntimeError(f"cerveau servi incomplet après le passage : {fin}")
    return bilan


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graphe", required=True)
    ap.add_argument(
        "--reprendre-de",
        type=Path,
        action="append",
        default=[],
        help="cerveau dont reprendre les vecteurs, s'il a le même encodeur (premier passage ; répétable)",
    )
    ap.add_argument(
        "--couche1",
        action="store_true",
        help="verser la couche 1 pour cette construction, même sans couche1 au registre",
    )
    m = ap.add_mutually_exclusive_group()
    m.add_argument("--complet", action="store_const", const="complet", dest="force", help="reconstruire en entier")
    m.add_argument("--en-place", action="store_const", const="en_place", dest="force", help="en place ou arrêt")
    ap.add_argument(
        "--plafond",
        type=int,
        help="secondes : refuser avant d'écrire un passage prévu plus long, et toute reconstruction non demandée",
    )
    ap.add_argument(
        "--compter",
        action="store_true",
        help="le plan du passage seul (mode, durée prévue, documents qui changent par nature), sans rien écrire",
    )
    ap.add_argument(
        "--tenir-les-cles",
        action="store_true",
        help="écrire les clés stables des tables du graphe (cles.json), sans toucher au cerveau",
    )
    ap.add_argument(
        "--aligner-releve",
        action="store_true",
        help="le relevé rejoint les synthèses que le cerveau tient déjà à l'identique (rien n'est écrit au cerveau) ; "
        "avec --compter : le compte seul, relevé inchangé",
    )
    a = ap.parse_args()
    if a.aligner_releve:
        print(json.dumps(aligner_releve(a.graphe, ecrire=not a.compter), ensure_ascii=False))
        return 0
    if a.tenir_les_cles:
        from newskit import graphe_cerveau  # noqa: PLC0415

        print(json.dumps(graphe_cerveau.tenir_les_cles(a.graphe), ensure_ascii=False))
        return 0
    if not BINAIRE.exists() or not PYTHON_CLIENT.exists():
        print(f"  CortexDB absent : {BINAIRE} et {PYTHON_CLIENT} (CHANTIER_PILOTE_CORTEXDB.md)", file=sys.stderr)
        return 2
    try:
        b = construire(a.graphe, a.reprendre_de, a.couche1, a.force, a.plafond, a.compter)
    except PassageRefuse as e:
        print(e.code, file=sys.stderr)
        return 3
    if a.compter:
        print(json.dumps(b, ensure_ascii=False, indent=1))
        return 0
    print(
        f"  {a.graphe} ({b['mode']}) : {b['inchanges']} inchangés, {b['remplaces']} remplacés, {b['ajoutes']} ajoutés, "
        f"{b['retires']} retirés ; {b['lots']} lots, {b['syntheses']} synthèses, {b['lignes']} morceaux ; vecteurs repris "
        f"{b['vecteurs_repris']}, encodés {b['vecteurs_encodes']} ({b['encodeur']}) ; {b['duree_s']} s"
    )
    print(json.dumps(b, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
