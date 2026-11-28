"""L'encodeur d'un passage écrit son compte quand son appelant l'arrête (SIGTERM) : sans lui, un passage ne dit pas
combien de vecteurs il a calculés (28.11.2026 : aucune ligne au journal après un passage de 33 minutes)."""

import socket
import subprocess
import sys
import textwrap
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

LANCEUR = textwrap.dedent(
    """
    import sys
    from newskit import embeddings_locaux as e, synthese as sy

    class Faux:
        def embed(self, liste):
            return [[0.0, 1.0] for _ in liste]

    sy.encodeur = lambda graphe: Faux()
    sys.argv = ["embeddings_locaux", "--graphe", "g", "--port", sys.argv[1]]
    sys.exit(e.main())
    """
)


def test_l_encodeur_arrete_par_son_appelant_ecrit_son_compte():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen(
        [sys.executable, "-c", LANCEUR, str(port)],
        stdout=subprocess.PIPE,
        text=True,
        env={"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"},
    )
    try:
        assert "encodeur local:Faux" in p.stdout.readline()
        p.terminate()
        sortie, _ = p.communicate(timeout=30)
    finally:
        p.kill()
    assert "vecteurs : 0 demandés, 0 calculés" in sortie
    assert p.returncode == 0
