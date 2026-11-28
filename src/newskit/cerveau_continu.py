"""Le passage continu : les fiches en attente entrent dans le cerveau que le serveur tient ouvert.

Un graphe continu (`cerveau_continu: true`) n'attend pas la nuit. Lancé toutes les quelques minutes, ce passage lit la
file des fiches (`file_fiches`), extrait la couche 2 des fiches denses sous le budget du jour, puis écrit chaque fiche
dans le serveur vivant, avec la clé d'écriture de l'édition : un document neuf s'ajoute, un document changé remplace
l'ancien, une fiche retirée quitte le cerveau. Le relevé des empreintes (`<g>.empreintes.json`), que la nuit lit, suit
chaque écriture ; un versement inchangé ne s'écrit pas.

Les synthèses et les alias suivent la même voie (Lauro, 28.11.2026, voie 2 : un seul écrivain). Le passage compare la
date et la taille de `synthese/notions.json` et d'`alias.json` à celles qu'il a vues (`<g>.continu.etat.json`) ; un
fichier changé, il écrit les seules synthèses dont l'empreinte a changé, retire celles qui ont quitté la pyramide et
fond les alias. Au-delà de `SYNTHESES_MAX` synthèses à écrire, il n'en écrit aucune et le dit : un tel nombre est un
changement de forme, que le passage de la nuit prévoit, plafonne et annonce.

Le passage attend sans rien faire pendant la routine du graphe, pendant une construction du cerveau, tant qu'un cerveau
prêt n'est pas mis en place, sans serveur vivant ou sans clé d'écriture. Les événements restent alors dans la file.

Une écriture interrompue laisse au relevé la marque « en cours » : le passage suivant remplace le document. Le contrôle
de la nuit compare tous les fichiers au cerveau et corrige ce que le passage continu ne voit pas (lots d'un graphe
inclus, arêtes gagnées par une fiche ancienne).

    python -m newskit.cerveau_continu --graphe <nom>
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from newskit import cerveau_cortexdb as cc
from newskit import config_sources as cfg
from newskit import fiche
from newskit import file_fiches
from newskit import lecture_cortexdb as lc
from newskit import puits_cortexdb as pc
from newskit import serveur_cortexdb as sc

EN_COURS = pc.EN_COURS  # au relevé, à la place d'une empreinte : l'écriture du document a commencé
LOT_MAX = 500  # événements traités par passage ; le reste attend le suivant
SYNTHESES_MAX = 300  # synthèses écrites par passage, 5 min environ ; au-delà, refus dit au bilan
ERREURS_DE_SUITE = 3  # passages en erreur de suite avant un signal au bilan de la nuit
CONSTRUCTION = "une construction du cerveau est en cours"


def releve(graphe: str) -> Path:
    """Le relevé des empreintes du cerveau servi : par identifiant de document, l'empreinte de son versement."""
    return cc.DOSSIER / f"{graphe}.empreintes.json"


def lire_releve(graphe: str) -> dict[str, str]:
    try:
        return json.loads(releve(graphe).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def noter(p: Path, ident: str, empreinte: str | None) -> None:
    """Écrit au relevé l'empreinte d'un document, la marque « en cours » avant son écriture, ou le retire (None)."""
    pc.noter_au_releve(p, ident, empreinte)


def du_jour(graphe: str) -> Path:
    """Les documents que le passage continu a écrits depuis le dernier contrôle de la nuit, avec leur empreinte."""
    return cc.DOSSIER / f"{graphe}.continu.jour.json"


def noter_du_jour(graphe: str, ident: str, empreinte: str | None) -> None:
    noter(du_jour(graphe), ident, empreinte)


def etat(graphe: str) -> Path:
    """Ce que le passage continu a vu et où il en est : date et taille de notions.json et d'alias.json à leur dernier
    passage réussi, synthèses alors au cerveau, refus et erreurs de suite."""
    return cc.DOSSIER / f"{graphe}.continu.etat.json"


def lire_etat(graphe: str) -> dict:
    try:
        d = json.loads(etat(graphe).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def ecrire_etat(graphe: str, d: dict) -> None:
    if d == lire_etat(graphe):
        return
    tmp = etat(graphe).with_name(etat(graphe).name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, etat(graphe))


def fichiers_suivis(graphe: str) -> dict[str, Path]:
    base = cfg.chemins_du_graphe(graphe)["base"]
    return {"synthese": base / "synthese" / "notions.json", "alias": base / "alias.json"}


def changes(graphe: str, vu: dict) -> dict[str, list[int]]:
    """Les fichiers suivis dont la date ou la taille diffère de celles vues : nom → [date en ns, taille]. Un fichier
    absent ne dit rien (jamais un retrait en masse tiré d'un fichier qui manque)."""
    out = {}
    for nom, p in fichiers_suivis(graphe).items():
        e = pc.etat_du_fichier(p)
        if e is not None and e != (vu.get("vus") or {}).get(nom):
            out[nom] = e
    return out


def syntheses_fabriquees(graphe: str, droits) -> dict[str, dict]:
    """Par identifiant de document, le versement de chaque synthèse de la pyramide qui a des phrases."""
    p = fichiers_suivis(graphe)["synthese"]
    notions = json.loads(p.read_text(encoding="utf-8"))["notions"] if p.exists() else {}
    relayee, out = pc.relayeur(droits), {}
    for cid, notion in notions.items():
        v = pc.synthese_vers_cortexdb(cid, notion, relayee)
        if v:
            out[v["document"]["document_id"]] = {**v, "nature": "synthese", "cid": cid}
    return out


def noms_verses(graphe: str, syntheses: dict[str, dict]) -> dict[str, set[str]]:
    """Identifiant de nœud → noms versés, pour `groupes_d_alias` : ceux que le passage de la nuit a notés aux témoins
    des fiches, et le nom de chaque synthèse. Aucun lot n'est relu."""
    noms: dict[str, set[str]] = {}
    try:
        fiches = json.loads((cc.DOSSIER / f"{graphe}.temoins.json").read_text(encoding="utf-8")).get("fiches") or {}
    except (OSError, ValueError):
        fiches = {}
    for t in fiches.values():
        for ident, liste in (t.get("noms") or {}).items():
            noms.setdefault(ident, set()).update(liste)
    for v in syntheses.values():
        noms.setdefault(v["cid"], set()).add(v["entites"][0]["name"])
    return noms


def orphelins_possibles(interrompus: list[str], par_ident: dict[str, str]) -> bool:
    return any(i not in par_ident for i in interrompus)


def controle(graphe: str) -> list[str]:
    """Ce que le bilan de la nuit doit dire du passage continu : erreurs de suite, refus, file qui déborde."""
    e, out = lire_etat(graphe), []
    if int(e.get("erreurs_de_suite") or 0) >= ERREURS_DE_SUITE:
        out.append(f"{e['erreurs_de_suite']} passages en erreur de suite ({e.get('erreur', '')[:160]})")
    if e.get("refus"):
        out.append(e["refus"])
    if (n := len(file_fiches.lire(graphe))) > LOT_MAX:
        out.append(f"{n} événements attendent dans la file")
    return out


def est_verse(graphe: str, chemin: str) -> bool:
    """La fiche (chemin relatif) est au cerveau servi : son document est au relevé, hors marque « en cours »."""
    return lire_releve(graphe).get(pc.court(chemin), EN_COURS) != EN_COURS


def routine_en_cours() -> str | None:
    from newskit import routine_hebdo as rh  # noqa: PLC0415 — module lourd, lu au passage

    return rh.graphe_en_routine()


def en_pause(graphe: str) -> bool:
    """La pause des routines (`cache/routines.pause`) vaut pour ce graphe, comme pour sa routine : sa ligne
    « sauf: <graphe>, <graphe> » laisse tourner les graphes nommés, ou ceux qui en incluent un."""
    try:
        texte = (pc.RACINE / "cache" / "routines.pause").read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    m = re.search(r"^sauf\s*:\s*(.+)$", texte, flags=re.M)
    exceptes = {x.strip() for x in m.group(1).split(",") if x.strip()} if m else set()
    return not (exceptes & {graphe, *cfg.graphes_inclus(graphe)})


def peut_passer(graphe: str) -> str:
    """La raison d'attendre, vide si le passage peut écrire. Le verrou du cerveau se prend à part, dans `passer`."""
    if not cfg.cerveau_continu(graphe):
        return "le graphe n'a pas de cerveau continu"
    if en_pause(graphe):
        return "les routines sont en pause"
    if routine_en_cours() == graphe:
        return "la routine du graphe est en cours"
    if sc.pret(cc.chemin_cerveau(graphe)).exists():
        return "un cerveau prêt attend sa mise en place"
    if not cc.servi(graphe):
        return "aucun serveur ne tient le cerveau ouvert"
    if lc.lire_adresse_ecriture(lc.fichier_adresse(graphe)) is None:
        return "le serveur ne publie pas de clé d'écriture"
    return ""


def a_traiter(evenements: list[dict], retenues: set[str]) -> dict[str, str]:
    """Par chemin, ce que le passage fait : « verser » ou « retirer ». Le dernier événement d'une fiche décide ; une
    fiche hors du graphe (`retenues` : les fiches que le squelette garde) ou absente du disque se retire."""
    out: dict[str, str] = {}
    for e in evenements:
        chemin = str(e.get("chemin") or "")
        if not chemin:
            continue
        retiree = e.get("sorte") == "retiree" or chemin not in retenues or not (pc.RACINE / chemin).exists()
        out.pop(chemin, None)  # le dernier événement prend aussi la dernière place
        out[chemin] = "retirer" if retiree else "verser"
    return out


def ordonner(chemins: list[str], au_fil: set[str], retard: list[str]) -> list[str]:
    """L'ordre d'un passage : les fiches du fil, puis les autres fiches en événement, puis le retard."""
    tous = list(dict.fromkeys([*chemins, *retard]))
    return [c for c in tous if c in au_fil] + [c for c in tous if c not in au_fil]


def au_fil(graphe: str) -> set[str]:
    """Les fiches des billets du fil et de sa pile : leurs articles paraissent, leur lot passe d'abord."""
    from newskit import fil  # noqa: PLC0415 — module lourd, lu au passage

    d = fil.lire(graphe)
    chemins = {str((b or {}).get("chemin") or "") for b in [*(d.get("billets") or []), *(d.get("pile") or [])]}
    return {c if c.endswith(".md") else c + ".md" for c in chemins if c}


def squelette_du_graphe(graphe: str) -> dict:
    return pc.squelette_du_graphe(graphe)


def structure_de(source: str) -> dict:
    return pc.structure_de(source)


def lot_de(source: str) -> dict | None:
    """Le lot de couche 2 de la fiche dans le graphe visé (`extraire_concepts.viser`), s'il existe."""
    from newskit import extraire_concepts as ec  # noqa: PLC0415

    chemin = pc.RACINE / source
    p = ec.LOTS / f"{ec.identifiant_de_fiche(chemin, fiche.lire_fichier(chemin)[0])}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _connexion(graphe: str, client):
    if client is not None:
        return contextlib.nullcontext(client)
    from cortexdb_client import CortexClient  # noqa: PLC0415 — présent dans le venv qui lance le passage

    adresse, jeton = lc.lire_adresse_ecriture(lc.fichier_adresse(graphe))
    return CortexClient.connect(adresse, token=jeton)


def passer(graphe: str, client=None, horloge=None) -> dict:
    """Un passage continu du graphe ; rend son bilan. `attente` y dit pourquoi rien n'a été fait, `erreur` pourquoi
    le passage s'est arrêté : la file n'est alors pas acquittée et le passage suivant rejoue."""
    bilan: dict = {"graphe": graphe}
    if cfg.cerveau_continu(graphe):
        file_fiches.ouvrir(graphe)  # dès le premier passage, les événements s'écrivent, même pendant une attente
    raison = peut_passer(graphe)
    if raison:
        return {**bilan, "attente": raison}
    with cc.verrou_du_cerveau(graphe, attendre=False) as pris:
        if not pris:
            return {**bilan, "attente": CONSTRUCTION}
        bilan = _passer(graphe, client, horloge or datetime.now, bilan)
    e = lire_etat(graphe)
    if "erreur" in bilan:
        ecrire_etat(
            graphe, {**e, "erreur": bilan["erreur"], "erreurs_de_suite": int(e.get("erreurs_de_suite") or 0) + 1}
        )
    elif e.get("erreur") or e.get("erreurs_de_suite"):
        ecrire_etat(graphe, {k: v for k, v in e.items() if k not in ("erreur", "erreurs_de_suite")})
    return bilan


def _passer(graphe: str, client, horloge, bilan: dict) -> dict:
    from newskit import extraire_concepts as ec  # noqa: PLC0415

    t0 = time.time()
    evenements = file_fiches.lire(graphe)[:LOT_MAX]
    bilan["evenements"] = len(evenements)
    p_releve, rel = releve(graphe), lire_releve(graphe)
    interrompus = [ident for ident, h in rel.items() if h == EN_COURS]
    decl = ec.viser(graphe)
    maintenant = horloge()
    budget = int(decl.get("couche2_continu_jour") or 0)
    faites = ec.faites_du_jour(ec.GRAPHE, maintenant.strftime("%Y-%m-%d")) if budget else 0
    retard = {
        f.relative_to(pc.RACINE).as_posix(): (f, h) for f, h in (ec.fiches_en_retard() if faites < budget else [])
    }
    du_fil = au_fil(graphe) if evenements or retard else set()
    en_evenement = list(dict.fromkeys(str(e.get("chemin") or "") for e in evenements if e.get("chemin")))
    candidates = [c for c in ordonner(en_evenement, du_fil, list(retard)) if c in retard]
    urgentes = [c for c in candidates if c in du_fil]
    n_fil, n_autres = ec.quota(budget, faites, maintenant, len(urgentes))
    liste = urgentes[:n_fil] + [c for c in candidates if c not in du_fil][:n_autres]
    vu = lire_etat(graphe)
    change = changes(graphe, vu)
    if not evenements and not interrompus and not liste and not change:
        return bilan
    if liste:
        extraction = ec.extraire([retard[c] for c in liste])
        bilan.update(extraites=extraction["faites"], echecs_d_extraction=extraction["echecs"])
    squelette = squelette_du_graphe(graphe)
    couche1 = pc.CoucheUn(squelette, pc.RACINE)
    canon = pc.canon_squelette({"nodes": squelette.get("nodes") or []})
    droits = cfg.charger_droits_auteurs()
    actions = a_traiter(evenements, couche1.fiches)
    for c in liste:
        if c in couche1.fiches:
            actions.setdefault(c, "verser")
    par_ident = {pc.court(c): c for c in couche1.fiches}
    # Une écriture interrompue peut être celle d'une synthèse : elle se rejoue, elle ne se retire pas.
    syntheses = syntheses_fabriquees(graphe, droits) if change or orphelins_possibles(interrompus, par_ident) else {}
    orphelins = []
    for ident in interrompus:  # une écriture interrompue se rejoue, événement ou non
        if ident in par_ident:
            actions.setdefault(par_ident[ident], "verser")
        elif ident not in {pc.court(c) for c in actions}:
            orphelins.append(ident)
    bilan["invalides"] = 0
    with _connexion(graphe, client) as cl:
        ep = pc.EnPlace(cl, rel, bilan, parties=pc.Parties(cc.DOSSIER / f"{graphe}.parties.db"))

        def retirer(ident: str) -> None:
            if ident in rel:
                try:
                    ep.retirer(ident)
                except Exception as e:  # noqa: BLE001 — grpc.RpcError, sans importer grpc ici
                    if "NOT_FOUND" not in str(e):  # un retrait rejoué : le document a déjà quitté le cerveau
                        raise
                noter(p_releve, ident, None)
                noter_du_jour(graphe, ident, None)
                del rel[ident]

        def ecrire(v: dict) -> None:
            ident = v["document"]["document_id"]
            classe, h = ep.juger(v)  # h : l'empreinte à laisser au relevé
            if classe in ("ajoutes", "remplaces"):
                noter(p_releve, ident, EN_COURS)
            ep.verser(v, {})
            if rel.get(ident) != h:
                noter(p_releve, ident, h)
                noter_du_jour(graphe, ident, h)
                rel[ident] = h

        try:
            for source in ordonner(list(actions), du_fil, []):
                v = None
                if actions[source] == "verser":
                    try:
                        v = pc.versement_d_une_fiche(
                            source,
                            lot_de(source),
                            couche1.d_une_fiche(source, structure_de(source)),
                            canon,
                            droits,
                            pc.RACINE,
                        )
                    except pc.LotInvalide as e:
                        bilan["invalides"] += 1
                        print(f"  !! {source} : {e}", file=sys.stderr)
                        continue
                if v is None:
                    retirer(pc.court(source))
                    continue
                ecrire(v)
            for ident in orphelins:
                if ident in syntheses:
                    ecrire(syntheses[ident])
                else:
                    retirer(ident)
            if "synthese" in change:
                a_ecrire = [v for v in syntheses.values() if ep.juger(v)[0] in ("ajoutes", "remplaces")]
                parties = [i for i in vu.get("syntheses") or [] if i not in syntheses and i in rel]
                bilan["syntheses"] = len(syntheses)
                if len(a_ecrire) > SYNTHESES_MAX:
                    bilan["refus"] = (
                        f"{len(a_ecrire)} synthèses à écrire, plus de {SYNTHESES_MAX} par passage : aucune n'est "
                        "écrite, le passage de la nuit les prévoit"
                    )
                    print(f"  !! {graphe} : {bilan['refus']}", file=sys.stderr)
                    del change["synthese"]
                else:
                    for v in syntheses.values():
                        ecrire(v)
                    for ident in parties:
                        retirer(ident)
            if "alias" in change:
                table = json.loads(fichiers_suivis(graphe)["alias"].read_text(encoding="utf-8"))
                bilan.update(pc.fondre_alias(ep.appel, pc.groupes_d_alias(table, noms_verses(graphe, syntheses))))
        except Exception as e:  # noqa: BLE001 — le serveur s'arrête entre deux appels : la file reste, le suivant rejoue
            bilan["erreur"] = f"{type(e).__name__} : {str(e)[:300]}"
    if "erreur" not in bilan:
        file_fiches.acquitter(graphe, len(evenements))
        if change or bilan.get("refus") != vu.get("refus"):
            neuf = {**vu, "vus": {**(vu.get("vus") or {}), **change}}
            if "synthese" in change:
                neuf["syntheses"] = sorted(syntheses)
            neuf.pop("refus", None)
            if bilan.get("refus"):
                neuf["refus"] = bilan["refus"]
            ecrire_etat(graphe, neuf)
    bilan["duree_s"] = round(time.time() - t0, 1)
    return bilan


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graphe", required=True)
    args = ap.parse_args(argv)
    bilan = passer(args.graphe)
    print(time.strftime("%Y-%m-%d %H:%M:%S"), json.dumps(bilan, ensure_ascii=False), flush=True)
    return 1 if "erreur" in bilan else 0


if __name__ == "__main__":
    sys.exit(main())
