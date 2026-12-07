"""La lecture d'un PDF scanné par un modèle de vision (lecture_vlm, 07.12.2026).

Un scan n'a pas de couche de texte, ou une couche tirée d'une OCR où les formules sont fausses. Le moteur le reconnaît
à la surface des pages couverte par des images, et le fait transcrire page à page par `claude -p`, qui lit le PDF avec
l'outil Read les pages que le moteur a dessinées en PNG. Les tranches transcrites se gardent : une tranche refusée
ne fait pas refaire les autres. Une réponse trop courte pour ses pages (un message d'erreur) se refuse."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from newskit import couts, fiche, lecture_vlm

LARGEUR, HAUTEUR = 612, 792


def pdf(chemin: Path, pages: list[float]) -> Path:
    """Un PDF dont chaque page dessine une image couvrant la part donnée de sa surface (0 : aucune image)."""
    w = PdfWriter()
    for part in pages:
        page = w.add_blank_page(LARGEUR, HAUTEUR)
        if not part:
            continue
        image = DecodedStreamObject()
        image.set_data(b"\x00" * 4)
        image.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Image"),
                NameObject("/Width"): NumberObject(2),
                NameObject("/Height"): NumberObject(2),
                NameObject("/ColorSpace"): NameObject("/DeviceGray"),
                NameObject("/BitsPerComponent"): NumberObject(8),
            }
        )
        cote = (part**0.5) * LARGEUR, (part**0.5) * HAUTEUR
        contenu = DecodedStreamObject()
        contenu.set_data(f"q {cote[0]:.2f} 0 0 {cote[1]:.2f} 0 0 cm /Im0 Do Q".encode())
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): w._add_object(image)})}
        )
        page[NameObject("/Contents")] = ArrayObject([w._add_object(contenu)])
    with open(chemin, "wb") as f:
        w.write(f)
    return chemin


PAGE = " ".join(["mot"] * 400)  # une page transcrite


class Claude:
    """Un faux `claude -p` : rend une transcription par appel (« transcription n » puis du texte), ou échoue à l'appel
    demandé ; `reponse` remplace la transcription."""

    def __init__(self, echec: int | None = None, reponse: str | None = None):
        self.echec, self.reponse, self.appels = echec, reponse, []

    def __call__(self, args, input=None, cwd=None, **k):
        images = sorted(p.name for p in cwd.glob("*.png"))
        self.appels.append({"args": args, "invite": input, "cwd": cwd, "images": images})
        n = len(self.appels)
        texte = self.reponse if self.reponse is not None else f"transcription {n} {PAGE}"
        env = {"type": "result", "result": texte, "is_error": n == self.echec, "stop_reason": "end_turn"}
        return subprocess.CompletedProcess(args, int(n == self.echec), stdout=json.dumps(env), stderr="")


@pytest.fixture
def sans_registre(monkeypatch):
    monkeypatch.setattr(couts, "en_limite", lambda: False)
    monkeypatch.setattr(couts, "enregistrer", lambda *a, **k: json.loads(getattr(a[3], "stdout", "") or "{}"))

    def dessiner(pdf, debut, fin, dossier):  # pypdfium2 n'est pas une dépendance des tests
        dossier.mkdir(parents=True, exist_ok=True)
        images = [dossier / f"page-{i:04d}.png" for i in range(debut, fin + 1)]
        for image in images:
            image.write_bytes(b"PNG")
        return images

    monkeypatch.setattr(lecture_vlm, "dessiner", dessiner)


# --- la reconnaissance d'un scan


def test_une_page_couverte_par_une_image_est_un_scan(tmp_path):
    p = pdf(tmp_path / "a.pdf", [1.0, 0.9, 0.5, 0])
    assert lecture_vlm.pages_scannees(p) == (2, 4)


def test_un_document_dont_la_moitie_des_pages_sont_des_scans_passe_au_vlm(tmp_path):
    texte = " ".join(["mot"] * 2000)
    assert lecture_vlm.faut_il(pdf(tmp_path / "a.pdf", [1.0, 1.0, 0, 0]), texte)
    assert not lecture_vlm.faut_il(pdf(tmp_path / "b.pdf", [1.0, 0, 0, 0]), texte)


def test_un_pdf_natif_avec_une_figure_ne_passe_pas_au_vlm(tmp_path):
    assert not lecture_vlm.faut_il(pdf(tmp_path / "a.pdf", [0.5, 0.5]), " ".join(["mot"] * 1000))


def test_un_pdf_sans_couche_de_texte_passe_au_vlm(tmp_path):
    assert lecture_vlm.faut_il(pdf(tmp_path / "a.pdf", [0, 0]), "")


def test_le_mode_l_emporte_sur_la_mesure(tmp_path):
    p = pdf(tmp_path / "a.pdf", [1.0])
    assert not lecture_vlm.faut_il(p, "", "jamais")
    assert lecture_vlm.faut_il(pdf(tmp_path / "b.pdf", [0]), " ".join(["mot"] * 1000), "toujours")


def test_un_pdf_illisible_ne_passe_pas_au_vlm(tmp_path):
    p = tmp_path / "a.pdf"
    p.write_bytes(b"%PDF")
    assert not lecture_vlm.faut_il(p, "")


# --- la transcription


def test_les_tranches_couvrent_toutes_les_pages():
    assert lecture_vlm.tranches(23, 10) == [(1, 10), (11, 20), (21, 23)]
    assert lecture_vlm.tranches(0) == []


def test_chaque_tranche_part_par_claude_p_qui_lit_les_images_des_pages(tmp_path, sans_registre, monkeypatch):
    claude = Claude()
    monkeypatch.setattr(lecture_vlm.subprocess, "run", claude)
    p = pdf(tmp_path / "scan.pdf", [1.0] * 12)
    t = lecture_vlm.transcrire(p, tmp_path / "scan.vlm")
    assert t == f"transcription 1 {PAGE}\n\ntranscription 2 {PAGE}"
    assert [a["cwd"] for a in claude.appels] == [tmp_path / "scan.vlm"] * 2
    assert claude.appels[1]["images"] == ["page-0011.png", "page-0012.png"]
    assert "`page-0001.png`" in claude.appels[0]["invite"] and "`page-0010.png`" in claude.appels[0]["invite"]
    args = claude.appels[0]["args"]
    assert args[args.index("--tools") + 1] == "Read" and args[args.index("--allowedTools") + 1] == "Read"
    assert not list((tmp_path / "scan.vlm").glob("*.png"))  # les images s'effacent après leur tranche


def test_un_message_d_erreur_n_est_pas_une_transcription(tmp_path, sans_registre, monkeypatch):
    erreur = "Je n'ai pas pu faire la transcription : pdftoppm is not installed. " + " ".join(["mot"] * 150)
    monkeypatch.setattr(lecture_vlm.subprocess, "run", Claude(reponse=erreur))
    assert lecture_vlm.transcrire(pdf(tmp_path / "scan.pdf", [1.0] * 10), tmp_path / "scan.vlm") is None
    assert not list((tmp_path / "scan.vlm").glob("*.md"))


def test_sans_pypdfium2_aucun_appel(tmp_path, sans_registre, monkeypatch):
    def absent(*a):
        raise ImportError("pypdfium2")

    claude = Claude()
    monkeypatch.setattr(lecture_vlm, "dessiner", absent)
    monkeypatch.setattr(lecture_vlm.subprocess, "run", claude)
    assert lecture_vlm.transcrire(pdf(tmp_path / "scan.pdf", [1.0]), tmp_path / "scan.vlm") is None
    assert claude.appels == []


def test_une_tranche_refusee_ne_fait_pas_refaire_les_autres(tmp_path, sans_registre, monkeypatch):
    p = pdf(tmp_path / "scan.pdf", [1.0] * 25)
    monkeypatch.setattr(lecture_vlm.subprocess, "run", Claude(echec=2))
    assert lecture_vlm.transcrire(p, tmp_path / "scan.vlm") is None
    assert sorted(f.name for f in (tmp_path / "scan.vlm").iterdir()) == ["0001-0010.md"]
    claude = Claude()
    monkeypatch.setattr(lecture_vlm.subprocess, "run", claude)
    t = lecture_vlm.transcrire(p, tmp_path / "scan.vlm")
    assert len(claude.appels) == 2 and t.startswith("transcription 1 ")  # la tranche gardée vient du premier passage


def test_en_limite_aucun_appel(tmp_path, sans_registre, monkeypatch):
    claude = Claude()
    monkeypatch.setattr(lecture_vlm.subprocess, "run", claude)
    monkeypatch.setattr(couts, "en_limite", lambda: True)
    assert lecture_vlm.transcrire(pdf(tmp_path / "scan.pdf", [1.0]), tmp_path / "scan.vlm") is None
    assert claude.appels == []


def test_chaque_appel_a_sa_ligne_au_registre_sous_le_poste_vlm(tmp_path, sans_registre, monkeypatch):
    lignes = []
    monkeypatch.setattr(couts, "enregistrer", lambda poste, *a, **k: lignes.append((poste, k.get("note"))) or {})
    monkeypatch.setattr(lecture_vlm.subprocess, "run", Claude())
    lecture_vlm.transcrire(pdf(tmp_path / "scan.pdf", [1.0] * 3), tmp_path / "scan.vlm", "g", "cle")
    assert lignes == [("vlm", "cle pages 1-3")]


# --- le branchement dans la lecture du texte intégral (procedes_passes.texte)


def test_un_scan_se_lit_par_le_vlm_et_ses_tranches_s_effacent_a_la_fin(tmp_path, sans_registre, monkeypatch):
    from newskit import procedes_passes as pp  # noqa: PLC0415

    monkeypatch.setattr(pp, "RACINE", tmp_path)
    monkeypatch.setattr(pp, "PAUSE", 0)
    monkeypatch.setattr(pp, "telecharger", lambda url, chemin: pdf(chemin, [1.0, 1.0]))
    monkeypatch.setattr(lecture_vlm.subprocess, "run", Claude())
    decl = {"texte": {"integral": True, "adresse": "https://exemple.org/{x}", "mots_max": 1000, "vlm": "auto"}}
    p = tmp_path / "fiche.md"
    fiche.ecrire(p, {"title": "Un scan", "x": "1"}, "# Un scan\n", strict=False, hors_graphe=True)
    assert pp.texte(p, {"x": "1"}, "cle", decl, "g").startswith("transcription 1 mot mot")
    assert (tmp_path / "cache" / "procedes" / "textes" / "cle.vlm" / "0001-0002.md").exists()
    assert not list((tmp_path / "cache" / "procedes").rglob("*.pdf"))
    pp.achever("papier", {"passes": []}, p, "cle")
    assert not (tmp_path / "cache" / "procedes" / "textes" / "cle.vlm").exists()


def test_en_mode_jamais_un_scan_garde_le_texte_de_pypdf(tmp_path, sans_registre, monkeypatch):
    from newskit import procedes_passes as pp  # noqa: PLC0415

    monkeypatch.setattr(pp, "RACINE", tmp_path)
    monkeypatch.setattr(pp, "PAUSE", 0)
    monkeypatch.setattr(pp, "telecharger", lambda url, chemin: pdf(chemin, [1.0]))
    claude = Claude()
    monkeypatch.setattr(lecture_vlm.subprocess, "run", claude)
    decl = {"texte": {"integral": True, "adresse": "https://exemple.org/{x}", "mots_max": 1000, "vlm": "jamais"}}
    assert pp.texte(tmp_path / "f.md", {"x": "1"}, "cle", decl) == ""
    assert claude.appels == []
