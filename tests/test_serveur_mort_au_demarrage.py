"""Un serveur de cerveau mort au démarrage se voit tout de suite (28.11.2026). Incident : à 17:36 UTC, l'aiguilleur a
relancé le cerveau d'ai-engineering pendant que la reconstruction finissait d'écrire le fichier ; cortexdb-grpc est
sorti en cinq secondes (« database is locked »), mais `attendre_port` a attendu le port 900 s sans regarder le
processus. La place du cerveau restait prise : le site du graphe a répondu « indisponible » pendant un quart d'heure."""

import subprocess
import sys
import time

import pytest

from newskit import cerveau_cortexdb as cc


def test_un_processus_mort_arrete_l_attente_du_port_et_dit_son_code():
    p = subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(3)"])
    t0 = time.time()
    with pytest.raises(RuntimeError, match="mort, code 3"):
        cc.attendre_port(cc.port_libre(), 30, p)
    assert time.time() - t0 < 5


def test_sans_processus_l_attente_garde_son_delai():
    t0 = time.time()
    with pytest.raises(RuntimeError, match="jamais ouvert"):
        cc.attendre_port(cc.port_libre(), 0.7)
    assert 0.6 < time.time() - t0 < 3


def test_l_aiguilleur_et_les_serveurs_donnent_leur_processus_a_l_attente():
    from pathlib import Path

    src = Path(cc.__file__).parent
    assert "cc.attendre_port(port, cc.CHAUFFE, p)" in (src / "aiguilleur_cortexdb.py").read_text(encoding="utf-8")
    assert "cc.attendre_port(port, cc.CHAUFFE, p)" in (src / "serveur_cortexdb.py").read_text(encoding="utf-8")
    assert "attendre_port(self.port, self.delai, self.p)" in (src / "cerveau_cortexdb.py").read_text(encoding="utf-8")
