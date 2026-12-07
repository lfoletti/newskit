"""La lecture d'un PDF scanné par un modèle de vision (VLM), branchement de la lecture du texte intégral (07.12.2026).

`pypdf` lit la couche de texte d'un PDF. Un scan n'en a pas (texte vide), ou en a une tirée d'une reconnaissance de
caractères (OCR) : le texte se lit, mais les formules, les indices et les tableaux y sont faux. Les passes d'un procédé
reposent sur ces formules. Un document scanné se lit donc page à page par `claude -p`, qui ouvre le PDF avec l'outil
Read : le modèle voit les pages comme des images.

Le réglage, par type de contenu (procedes.py) : `texte: {vlm: auto}` (défaut), `toujours` ou `jamais`.
En `auto`, un document passe au VLM quand la moitié de ses pages au moins sont des scans, ou quand sa couche de texte
est presque vide. Une page est un scan quand des images dessinées couvrent 80 % de sa surface au moins. Mesure sur
24 PDF de papiers (07.12.2026) : les 10 scans ont 99 à 100 % de leurs pages couvertes ; les 14 PDF natifs, aucune
(51 % de surface au plus, pour une page de figures).

Chaque tranche de pages transcrite se garde à part : une tranche refusée (limite d'usage, délai) n'oblige pas à
refaire les autres au passage suivant. Chaque appel a sa ligne au registre des coûts, sous le poste `vlm`.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

MODES = ("auto", "toujours", "jamais")
COUVERTURE_PAGE = 0.8  # part de la surface d'une page couverte par des images dessinées : une page scannée
PART_SCAN = 0.5  # part des pages scannées à partir de laquelle le document se lit par le VLM
MOTS_MIN_PAGE = 40  # sous ce nombre moyen de mots par page, la couche de texte est tenue pour absente
PAGES_PAR_APPEL = 10  # l'outil Read lit au plus 20 pages d'un PDF par appel
DELAI = 900  # secondes par appel
POSTE = "vlm"
CONSIGNE = """Lis le fichier PDF `{fichier}` avec l'outil Read, pages {debut} à {fin} (paramètre pages="{debut}-{fin}").
Les pages sont des images scannées. Transcris-les fidèlement, dans l'ordre, sans résumer ni commenter.
- Garde la langue du document.
- Écris les formules en LaTeX : $...$ dans le texte, $$...$$ pour une formule isolée.
- Écris les tableaux en Markdown.
- Pour une figure, écris sa légende et une ligne [Figure : ce qu'elle montre].
- Pour un passage illisible, écris [illisible].
Réponds seulement par la transcription."""


def couverture(page) -> float:
    """La part de la surface de la page couverte par les images qu'elle dessine (opérateur Do)."""
    largeur, hauteur = float(page.mediabox.width), float(page.mediabox.height)
    if largeur <= 0 or hauteur <= 0:
        return 0.0
    ressources = page.get("/Resources")
    objets = ressources.get_object().get("/XObject") if ressources else None
    objets = objets.get_object() if objets else {}
    images = {k for k in objets if objets[k].get_object().get("/Subtype") == "/Image"}
    if not images:
        return 0.0
    aire = [0.0]

    def visiter(op, args, cm, tm):
        if op == b"Do" and args and args[0] in images:
            aire[0] += abs(cm[0] * cm[3] - cm[1] * cm[2])  # l'image unité, posée par la matrice courante

    page.extract_text(visitor_operand_before=visiter)
    return min(aire[0] / (largeur * hauteur), 1.0)


def pages_scannees(pdf: Path) -> tuple[int, int]:
    """(pages scannées, pages) du PDF."""
    from pypdf import PdfReader  # noqa: PLC0415

    pages = PdfReader(str(pdf)).pages
    return sum(couverture(p) >= COUVERTURE_PAGE for p in pages), len(pages)


def faut_il(pdf: Path, brut: str, mode: str = "auto") -> bool:
    """Vrai quand le PDF se lit par le VLM. Un PDF illisible pour pypdf ne passe pas au VLM."""
    if mode == "jamais":
        return False
    if mode == "toujours":
        return True
    try:
        scans, n = pages_scannees(pdf)
    except Exception:  # noqa: BLE001 — PDF mal formé : la lecture ordinaire décide
        return False
    if not n:
        return False
    return scans / n >= PART_SCAN or len(brut.split()) < MOTS_MIN_PAGE * n


def tranches(n: int, taille: int = PAGES_PAR_APPEL) -> list[tuple[int, int]]:
    """Les tranches de pages (première, dernière), numérotées à partir de 1."""
    return [(a, min(a + taille - 1, n)) for a in range(1, n + 1, taille)]


def appeler(pdf: Path, debut: int, fin: int, graphe: str | None, note: str) -> str | None:
    """La transcription des pages `debut` à `fin` par `claude -p`, consignée au registre ; None sur un échec."""
    from newskit import couts, media  # noqa: PLC0415

    if couts.en_limite():
        return None
    modele = media.modele("extraction")
    args = [*couts.CLAUDE_P, "--no-session-persistence", "--tools", "Read", "--allowedTools", "Read"]
    args += ["--output-format", "json", "--model", modele]
    invite = CONSIGNE.format(fichier=pdf.name, debut=debut, fin=fin)
    t0 = time.time()
    try:
        r = subprocess.run(
            args, input=invite, capture_output=True, text=True, encoding="utf-8", timeout=DELAI, cwd=pdf.parent
        )
    except subprocess.TimeoutExpired:
        couts.enregistrer(POSTE, graphe, modele, None, time.time() - t0, note=f"{note} : délai dépassé")
        return None
    env = couts.enregistrer(POSTE, graphe, modele, r, time.time() - t0, note=note) or {}
    if r.returncode != 0 or env.get("is_error") or env.get("stop_reason") == "refusal":
        return None
    t = str(env.get("result") or "").strip()
    return t or None


def transcrire(pdf: Path, dossier: Path, graphe: str | None = None, note: str = "") -> str | None:
    """Le texte du PDF transcrit par tranches. Chaque tranche se garde dans `dossier` ; None tant qu'une manque."""
    from pypdf import PdfReader  # noqa: PLC0415

    n = len(PdfReader(str(pdf)).pages)
    morceaux = []
    for debut, fin in tranches(n):
        f = dossier / f"{debut:04d}-{fin:04d}.md"
        if not f.exists():
            t = appeler(pdf, debut, fin, graphe, f"{note} pages {debut}-{fin}".strip())
            if t is None:
                return None
            dossier.mkdir(parents=True, exist_ok=True)
            f.write_text(t, encoding="utf-8")
        morceaux.append(f.read_text(encoding="utf-8"))
    return "\n\n".join(morceaux)
