#!/usr/bin/env python3
"""L'encodeur du moteur derrière une adresse compatible OpenAI (POST /embeddings), pour le bras « vecteurs » du
pilote CortexDB (CHANTIER_PILOTE_CORTEXDB.md) : CortexDB v2.136.0 n'appelle que ce protocole (OPENAI_BASE_URL). Écoute
sur 127.0.0.1 seulement ; même encodeur que l'index du graphe (`synthese.encodeur(graphe)`), aucun appel payant.

    python3 -m newskit.embeddings_locaux --graphe <graphe> --port 47900
    OPENAI_BASE_URL=http://127.0.0.1:47900/v1 CORTEXDB_EMBED_MODEL=local CORTEXDB_EMBED_DIM=<dim> cortexdb-grpc

La mémoire des vecteurs (`--memoire`, Lauro, 28.11.2026 : « ne fais plus jamais de travail inutile ») : un texte déjà
encodé ne se recalcule pas. Un document refait dans le cerveau (un retrait dans son lot, quelques morceaux changés)
renvoyait tous ses morceaux à l'encodeur : 6 à 13 s par document sur le serveur, 35 000 morceaux identiques pour 394
fiches. La mémoire se sème une fois du cerveau (`--semer`), qui tient déjà le vecteur de chaque morceau.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np


def textes(corps: dict) -> list[str]:
    x = corps.get("input")
    return [x] if isinstance(x, str) else [str(t) for t in x or []]


def reponse(vecteurs, modele: str) -> dict:
    return {
        "object": "list",
        "model": modele,
        "data": [
            {"object": "embedding", "index": i, "embedding": [float(v) for v in vec]} for i, vec in enumerate(vecteurs)
        ],
    }


def cle(texte: str) -> bytes:
    return hashlib.sha256(texte.encode("utf-8")).digest()[:16]


class Memoire:
    """Les vecteurs déjà calculés d'un graphe, par empreinte du texte, dans un fichier SQLite. Elle vaut pour un
    encodeur et une dimension : un autre encodeur la vide. Les vecteurs s'y gardent en float32, comme le cerveau les
    tient (vérifié le 28.11.2026 : le vecteur du cerveau est celui de l'encodeur, arrondi à float32)."""

    def __init__(self, chemin: Path, modele: str, dim: int):
        self.dim, self.verrou = dim, threading.Lock()
        self.c = sqlite3.connect(chemin, check_same_thread=False, timeout=60)
        self.c.execute("CREATE TABLE IF NOT EXISTS vecteurs (h BLOB PRIMARY KEY, v BLOB)")
        self.c.execute("CREATE TABLE IF NOT EXISTS pour (cle TEXT PRIMARY KEY, valeur TEXT)")
        pour = f"{modele}|{dim}"
        if (self.c.execute("SELECT valeur FROM pour WHERE cle = 'encodeur'").fetchone() or [pour])[0] != pour:
            self.c.execute("DELETE FROM vecteurs")
            self.c.execute("DELETE FROM pour")
        self.c.execute("INSERT OR REPLACE INTO pour VALUES ('encodeur', ?)", (pour,))
        self.c.commit()

    def lire(self, liste: list[str]) -> list[np.ndarray | None]:
        with self.verrou:
            return [
                np.frombuffer(l[0], dtype="<f4") if l else None
                for l in (self.c.execute("SELECT v FROM vecteurs WHERE h = ?", (cle(t),)).fetchone() for t in liste)
            ]

    def ecrire(self, paires: list[tuple[str, np.ndarray]]) -> None:
        with self.verrou:
            self.c.executemany(
                "INSERT OR REPLACE INTO vecteurs VALUES (?, ?)",
                [(cle(t), np.asarray(v, dtype="<f4").tobytes()) for t, v in paires],
            )
            self.c.commit()

    def semer(self, cerveau: Path) -> int:
        """Prend au cerveau le vecteur de chaque morceau encodé (4 octets d'en-tête, puis `dim` float32). Une seule
        fois : ensuite l'encodeur garde lui-même tout ce qu'il calcule. Par lots, le verrou rendu entre deux : une
        demande d'encodage n'attend pas la fin de la semence. Rend le nombre de vecteurs ajoutés."""
        with self.verrou:
            if self.c.execute("SELECT 1 FROM pour WHERE cle = 'seme'").fetchone() or not cerveau.exists():
                return 0
            avant = self.c.execute("SELECT count(*) FROM vecteurs").fetchone()[0]
        source = sqlite3.connect(f"file:{cerveau}?mode=ro", uri=True)
        try:
            lignes = source.execute(
                "SELECT content, vector FROM embeddings WHERE length(vector) = ?", (4 * self.dim + 4,)
            )
            while lot := lignes.fetchmany(2000):
                with self.verrou:
                    self.c.executemany(
                        "INSERT OR IGNORE INTO vecteurs VALUES (?, ?)", [(cle(t or ""), v[4:]) for t, v in lot]
                    )
                    self.c.commit()
        finally:
            source.close()
        with self.verrou:
            self.c.execute("INSERT OR REPLACE INTO pour VALUES ('seme', '1')")
            self.c.commit()
            return self.c.execute("SELECT count(*) FROM vecteurs").fetchone()[0] - avant


def vecteurs(enc, memoire: Memoire | None, liste: list[str]) -> list:
    """Le vecteur de chaque texte, dans l'ordre : celui de la mémoire s'il y est, sinon celui de l'encodeur, appelé
    une fois pour les textes inconnus et gardé."""
    if memoire is None:
        return list(enc.embed(liste))
    try:
        sortie = memoire.lire(liste)
    except sqlite3.Error as e:  # la mémoire épargne un calcul : en panne, elle ne fait jamais échouer un encodage
        print(f"mémoire des vecteurs illisible ({e}) : tout se calcule", file=sys.stderr, flush=True)
        return list(enc.embed(liste))
    inconnus = list(dict.fromkeys(t for t, v in zip(liste, sortie, strict=True) if v is None))
    if inconnus:
        neufs = dict(zip(inconnus, (np.asarray(v, dtype="<f4") for v in enc.embed(inconnus)), strict=True))
        try:
            memoire.ecrire(list(neufs.items()))
        except sqlite3.Error as e:
            print(f"mémoire des vecteurs non écrite ({e})", file=sys.stderr, flush=True)
        sortie = [neufs[t] if v is None else v for t, v in zip(liste, sortie, strict=True)]
    return sortie


def main() -> int:
    from newskit import synthese as sy  # noqa: PLC0415

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graphe", required=True)
    ap.add_argument("--port", type=int, default=47900)
    ap.add_argument(
        "--memoire", type=Path, help="fichier des vecteurs déjà calculés : un texte connu ne se recalcule pas"
    )
    ap.add_argument("--semer", type=Path, help="avec --memoire : le cerveau dont prendre les vecteurs déjà encodés")
    ap.add_argument("--semer-seulement", action="store_true", help="semer la mémoire, puis sortir sans servir")
    a = ap.parse_args()
    if a.semer_seulement and not (a.memoire and a.semer):
        ap.error("--semer-seulement demande --memoire et --semer")
    enc = sy.encodeur(a.graphe)
    dim = len(next(iter(enc.embed(["dimension"]))))
    modele = f"local:{type(enc).__name__}"
    memoire = Memoire(a.memoire, modele, dim) if a.memoire else None
    if a.semer_seulement:
        print(f"mémoire des vecteurs : {memoire.semer(a.semer)} pris à {a.semer.name}", flush=True)
        return 0
    compte = {"demandes": 0, "calcules": 0}

    # L'appelant arrête l'encodeur par SIGTERM, qui tue Python sans passer par `finally` : le compte du passage ne
    # s'écrivait jamais (28.11.2026, passage d'un graphe d'ingénierie : aucune ligne « vecteurs : … » au journal).
    # Écrit sans passer par le tampon de `print` : un signal reçu pendant une écriture le trouverait occupé.
    def arreter(*_):
        os.write(1, f"vecteurs : {compte['demandes']} demandés, {compte['calcules']} calculés\n".encode())
        os._exit(0)

    signal.signal(signal.SIGTERM, arreter)
    print(f"encodeur {modele}, dimension {dim}, http://127.0.0.1:{a.port}/v1", flush=True)
    if memoire and a.semer:
        # Après l'annonce, hors du chemin des demandes : semer un grand cerveau prend des minutes sur un disque lent.
        threading.Thread(
            target=lambda: print(f"mémoire des vecteurs : {memoire.semer(a.semer)} pris à {a.semer.name}", flush=True),
            daemon=True,
        ).start()

    class Compteur:
        def embed(self, liste):
            compte["calcules"] += len(liste)
            return enc.embed(liste)

    class Service(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            if not self.path.rstrip("/").endswith("/embeddings"):
                self.send_error(404)
                return
            corps = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            liste = textes(corps)
            compte["demandes"] += len(liste)
            sortie = json.dumps(reponse(vecteurs(Compteur(), memoire, liste), modele)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(sortie)))
            self.end_headers()
            self.wfile.write(sortie)

        def log_message(self, *args):
            pass

    ThreadingHTTPServer(("127.0.0.1", a.port), Service).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
