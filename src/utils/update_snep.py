"""Script de mise à jour automatique des certifications SNEP"""

import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import requests

# Configurer l'encodage UTF-8 pour la console Windows
if sys.platform == "win32" and "pytest" not in sys.modules:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


from src.config import DATA_PATH
from src.observability import repository as usage_repository
from src.observability import source_usage
from src.observability.registry import Flow
from src.utils import cert_store, snep_vues
from src.utils.cert_recherche import Issue, Verdict, conclure
from src.utils.fichiers_json import ecrire_texte_atomique
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Clé de `source_health.SOURCES` sous laquelle cet usage est compté.
_SOURCE = "snep"


def safe_print(message: str):
    """Print sécurisé qui utilise logger si stdout est fermé"""
    try:
        print(message)
    except (ValueError, AttributeError, OSError):
        # stdout fermé ou non disponible - utiliser le logger
        logger.info(message)


def _merge_csv_history(history_path: Path, new_path: Path) -> int:
    """
    Fusionne l'historique (backup) avec le nouvel export téléchargé.
    L'export SNEP ne contient qu'une fenêtre récente : le résultat est
    l'union dédupliquée (historique + nouveautés), écrite dans new_path.
    Retourne le nombre de nouvelles lignes apportées par l'export.
    """
    history_raw = history_path.read_text(encoding="utf-8-sig")
    new_raw = new_path.read_text(encoding="utf-8-sig")

    history_lines = history_raw.splitlines()
    new_lines = new_raw.splitlines()
    if not history_lines:
        return 0

    header = history_lines[0]
    seen = set()
    merged = []
    for line in history_lines[1:]:
        key = line.strip()
        if key and key not in seen:
            seen.add(key)
            merged.append(line)

    added = 0
    for line in new_lines[1:]:
        key = line.strip()
        if key and key not in seen:
            seen.add(key)
            merged.append(line)
            added += 1

    new_path.write_text("﻿" + header + "\n" + "\n".join(merged) + "\n", encoding="utf-8")
    return added


def download_latest_snep_csv():
    """Télécharge la dernière version du CSV depuis le site SNEP"""
    safe_print("=" * 60)
    safe_print("MISE À JOUR DES CERTIFICATIONS SNEP")
    safe_print("=" * 60)

    # Construire l'URL dynamiquement basée sur la date actuelle
    # Format observé : https://snepmusique.com/wp-content/uploads/YYYY/MM/certif-.csv
    current_date = datetime.now()
    year = current_date.year
    month = f"{current_date.month:02d}"

    # Essayer plusieurs URLs possibles (mois actuel et précédent)
    prev_month_num = (current_date.month - 2) % 12 + 1  # janvier → 12, pas 0
    prev_year = year if current_date.month > 1 else year - 1
    urls_to_try = [
        f"https://snepmusique.com/wp-content/uploads/{year}/{month}/certif-.csv",
        f"https://snepmusique.com/wp-content/uploads/{prev_year}/{prev_month_num:02d}/certif-.csv",
        # URL de fallback si le pattern change
        "https://snepmusique.com/wp-content/uploads/certif-.csv",
    ]

    # Chemin de destination
    dest_dir = Path(DATA_PATH) / "certifications" / "snep"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / "certif-.csv"

    # Sauvegarde du brut existant — via la brique partagée, comme les trois
    # autres organismes et comme `snep_build.rebuild`. Ce site et celui du
    # nettoyeur y avaient échappé au lot 1 (2026-09-09) : nommage propre, à
    # côté du fichier, hors rétention — 16 copies de 1,2 Mo accumulées depuis
    # juin, que rien ne purgeait. Le chemin rendu sert ENSUITE d'historique à
    # `_merge_csv_history` : la copie est faite avant toute écriture, la
    # rétention ne peut pas l'atteindre (elle ne retire que les plus anciennes).
    backup_path = cert_store.sauvegarder(dest_path)
    if backup_path is not None:
        safe_print(f"✅ Backup créé : {backup_path.name}")

    # Essayer de télécharger le fichier
    for url in urls_to_try:
        if url is None:
            continue

        safe_print("\n🔍 Tentative de téléchargement depuis :")
        safe_print(f"   {url}")

        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://snepmusique.com/les-certifications/",
                "Accept": "text/csv,application/csv,text/plain,*/*",
            }

            response = source_usage.requests_get(_SOURCE, url, headers=headers, timeout=30)

            if response.status_code == 200:
                # Vérifier que c'est bien un CSV — bloquer si ce n'est pas le cas
                # « text » couvrait `text/html` : une page d'erreur WordPress servie
                # en 200 passait pour un export et écrasait le brut (vu en test,
                # 2026-09-15). `text/plain` reste accepté (l'hébergeur ne type pas
                # toujours les CSV), `text/html` jamais.
                content_type = response.headers.get("Content-Type", "").lower()
                if "html" in content_type or (
                    "csv" not in content_type and "text" not in content_type
                ):
                    safe_print(
                        f"⚠️ Contenu ignoré (type inattendu : {content_type}), fichier existant conservé"
                    )
                    continue

                # Écriture atomique : temp → rename pour éviter la corruption
                # partielle. La FUSION avec l'historique a lieu DANS le fichier
                # temporaire, AVANT le `os.replace` : l'export SNEP est une
                # fenêtre glissante (quelques centaines de lignes) et l'écraser
                # ferait perdre les 12 000 lignes d'historique. Si la fusion
                # levait après le remplacement (ancien ordre), le brut restait
                # amputé alors que `os.replace` prétend être atomique — et c'est
                # le brut que lisent le validateur, le nettoyeur et cert_trous.
                import os
                import tempfile

                tmp_fd, tmp_name = tempfile.mkstemp(dir=dest_dir, suffix=".tmp")
                added = None
                try:
                    with os.fdopen(tmp_fd, "wb") as f:
                        f.write(response.content)
                    if backup_path and backup_path.exists():
                        added = _merge_csv_history(backup_path, Path(tmp_name))
                    os.replace(tmp_name, dest_path)
                except Exception:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
                    raise

                file_size = dest_path.stat().st_size
                safe_print("✅ Fichier téléchargé avec succès !")
                safe_print(f"   Taille : {file_size / 1024:.1f} KB")
                if added is not None:
                    safe_print(
                        f"🔀 Fusion avec l'historique : {added} nouvelle(s) certification(s) ajoutée(s)"
                    )

                return dest_path
            else:
                safe_print(f"❌ Erreur HTTP {response.status_code}")

        except requests.exceptions.RequestException as e:
            safe_print(f"❌ Erreur de connexion : {e}")
        except (OSError, ValueError) as e:
            safe_print(f"❌ Erreur inattendue : {e}")

    safe_print("\n⚠️ Impossible de télécharger le fichier CSV")
    safe_print("   Le fichier existant sera utilisé si disponible")

    if dest_path.exists():
        return dest_path
    return None


import random
import re as _re
import time

from src.config import DELAY_BETWEEN_REQUESTS, MAX_RETRIES, SELENIUM_TIMEOUT

_SNEP_BASE = "https://snepmusique.com/les-certifications/"
_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": _SNEP_BASE,
}
_CSV_HEADER = (
    "Interprete;Titre;Éditeur / Distributeur;Catégorie;"
    "Certification;Date de sortie;Date de constat"
)


def _get_session() -> "requests.Session":
    """Session HTTP réutilisable (connexions keep-alive, headers communs)."""
    s = requests.Session()
    s.headers.update(_HTTP_HEADERS)
    return s


def _fetch(session, url: str, timeout: int = None) -> str:
    """GET avec retries + backoff progressif (idée reprise du scraper Genius).

    Respecte MAX_RETRIES / DELAY_BETWEEN_REQUESTS de config.py. Lève la
    dernière exception si tous les essais échouent.

    Point de passage UNIQUE des lectures de pages (`?annee=`, `?interprete=`),
    donc le seul endroit où les OBSERVER (2026-09-17) : une page = un appel
    logique = un verdict, les relances étant des tentatives de ce même appel.
    Jusque-là seule la recherche par artiste comptait, via l'export.
    """
    timeout = timeout or SELENIUM_TIMEOUT
    last_exc = None
    with source_usage.observe(_SOURCE, label=url, voie="corpus", hors_morceau=True) as obs:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = session.get(url, timeout=timeout)
                code = getattr(resp, "status_code", None)
                if code is not None:
                    obs.note_status(code, headers=getattr(resp, "headers", None))
                resp.raise_for_status()
                return resp.text
            except requests.RequestException as e:
                last_exc = e
                if getattr(e, "response", None) is None:
                    # Pas de réponse (connexion, timeout) : rien n'a été noté.
                    source_usage.note_failure(_SOURCE, e, detail=f"essai {attempt}")
                if attempt < MAX_RETRIES:
                    time.sleep(DELAY_BETWEEN_REQUESTS * attempt)
        raise last_exc


def _parse_certifications_page(html: str) -> list:
    """Parse une page /les-certifications/ via les sélecteurs DOM des blocs
    `div.certification` (robuste, remplace l'ancien regex sur le texte brut).

    Structure d'un bloc (inspectée en live) :
        .certification
          .description > .categorie / .titre / .artiste / .editeur
          .certif.icon-XXX        (niveau : Or, Platine, Diamant…)
          .block_dates > .date (valeur + <span> "Date de sortie/constat")

    Retourne des lignes CSV (sans header) au format :
        Interprete;Titre;Éditeur;Catégorie;Certif;Date sortie;Date constat
    """
    from bs4 import BeautifulSoup

    def _clean(s: str) -> str:
        return _re.sub(r"\s+", " ", (s or "")).strip()

    soup = BeautifulSoup(html, "html.parser")
    rows = []
    incomplets: list[str] = []

    for block in soup.select("div.certification"):
        desc = block.select_one(".description")
        if desc is None:
            continue

        def field(sel, desc=desc):
            el = desc.select_one(sel)
            return _clean(el.get_text(" ", strip=True)) if el else ""

        categorie = field(".categorie")
        titre = field(".titre")
        artiste = field(".artiste")
        label = field(".editeur")

        cert_el = block.select_one(".certif")
        certif = _clean(cert_el.get_text(" ", strip=True)) if cert_el else ""

        sortie = constat = ""
        for d in block.select(".block_dates .date"):
            span = d.find("span")
            lab = span.get_text(strip=True).lower() if span else ""
            val = d.get_text(" ", strip=True)
            if span:
                val = val.replace(span.get_text(" ", strip=True), "")
            val = _clean(val)
            if "sortie" in lab:
                sortie = val
            elif "constat" in lab:
                constat = val

        # Ligne valide seulement si les champs indispensables sont présents
        if not (artiste and titre and certif and constat):
            incomplets.append(f"{artiste or '?'} — {titre or '?'}")
            continue
        rows.append(";".join([artiste, titre, label, categorie, certif, sortie, constat]))

    if incomplets:
        # Écartés, mais DITS (2026-09-24) : un libellé de date renommé par le
        # site viderait chaque bloc de son constat, et l'année paraîtrait
        # simplement vide.
        logger.warning(
            f"SNEP : {len(incomplets)} bloc(s) sans artiste/titre/palier/date de "
            f"constat écarté(s), ex. {incomplets[0]}"
        )
    return rows


def _row_key(fields: list) -> tuple:
    """Clé de déduplication stable (sans le label, qui varie entre sources).

    Les 4 derniers champs sont indexés par la FIN (2026-09-04). Le label est le
    seul champ de longueur variable : il peut contenir le séparateur `;`, auquel
    cas la ligne se découpe en 8 champs (cas réel, unique sur les 12 808 lignes
    du brut : « AYA NAKAMURA;DNK;"REC; 118 / WARNER MUSIC FRANCE";Albums;… »).
    Indexée par le DÉBUT, la clé de la ligne ENTRANTE cessait alors de coïncider
    avec celle de la ligne DÉJÀ EN BASE : la certification n'était jamais
    reconnue et se ré-ajoutait à chaque passage.
    """
    return (
        fields[0].strip().lower(),
        fields[1].strip().lower(),
        fields[-4],
        fields[-3],
        fields[-2],
        fields[-1],
    )


def _champs(line: str) -> list:
    """Champs d'une ligne du brut, guillemets CSV résolus (`snep_vues.champs`).

    Un `split(";")` voyait deux titres là où l'export SNEP quote un champ à
    guillemets (`"… (FROM ""SING"" …)"`) et le parseur de page l'écrit nu :
    8 lignes sur 323 confrontées au site le 2026-09-14, et chacune re-ajoutable
    à chaque passage sous l'autre écriture.
    """
    return snep_vues.champs(line)


def _load_existing(dest_path: Path):
    """Charge le CSV maître : retourne (header, lignes_existantes, set_de_clés)."""
    header = _CSV_HEADER
    existing_lines = []
    keys = set()
    if dest_path.exists():
        lines = dest_path.read_text(encoding="utf-8-sig").splitlines()
        if lines:
            header = lines[0]
            existing_lines = [line for line in lines[1:] if line.strip()]
            for line in existing_lines:
                f = _champs(line)
                if len(f) >= 7:
                    keys.add(_row_key(f))
    return header, existing_lines, keys


def _write_merged(dest_path: Path, header: str, existing_lines: list, new_lines: list):
    """Écrit l'union (existant + nouveautés) avec BOM UTF-8, si nouveautés."""
    if new_lines:
        ecrire_texte_atomique(
            dest_path,
            "﻿" + header + "\n" + "\n".join(existing_lines + new_lines) + "\n",
        )


def _discover_last_page(html: str) -> int:
    """Plus grand numéro de page présent dans les liens de pagination.

    C'est bien le nombre de TRANCHES de 30 de l'année (2025 : 51 liens pour
    1 528 certifications). Ce que ce nombre ne dit pas, c'est combien de blocs
    chaque page rend : la page N en rend 30×N, pas 30 — cf. `_lignes_de_lannee`.
    """
    nums = [int(n) for n in _re.findall(r"/page/(\d+)", html)]
    return max(nums) if nums else 1


def _pages_couvrantes(nb_pages: int) -> list[int]:
    """Pages à demander pour couvrir les tranches 1..nb_pages : 1, 2, 4, 8, 16…

    La page N rend les tranches **N à 2N−1** (cf. `_lignes_de_lannee`), donc la
    page 2^k couvre 2^k..2^(k+1)−1 : les puissances de deux pavent [1, P] sans
    trou ni recouvrement.
    """
    pages, n = [], 1
    while n <= nb_pages:
        pages.append(n)
        n *= 2
    return pages


def _lignes_de_lannee(session, year: int, html_p1: str, nb_pages: int) -> list | None:
    """Toutes les certifications de l'année : `_lignes_du_filtre` sur `?annee=`."""
    return _lignes_du_filtre(session, f"annee={year}", html_p1, nb_pages, libelle=f"Année {year}")


def _lignes_du_filtre(
    session, filtre: str, html_p1: str, nb_pages: int, *, libelle: str
) -> list | None:
    """Toutes les certifications d'un FILTRE du site (`annee=2001`, `interprete=NINHO`)
    en ~log₂(P) requêtes, ou None si le site ne se comporte pas comme mesuré
    (→ repli sur le parcours page à page). La mécanique est celle du SITE, pas de
    l'année : vérifié sur `?interprete=NINHO` le 2026-09-17 (p1=30, p2=60, p3=90,
    p4=120, p5=118 pour 238 blocs, même modèle à l'unité près).

    **Le site applique `LIMIT 30×N OFFSET 30×(N−1)`** — un `posts_per_page` qui
    suit le numéro de page. La page N ne rend donc pas la Nᵉ tranche de 30 mais
    les tranches N à min(2N−1, P). Mesuré le 2026-09-06 sur 2025 (P=51, 1 528
    certifs), le modèle `min(30N, total − 30(N−1))` colle à l'unité près :

        p1=30  p2=60  p3=90  p19=570  p25=750  p26=778  p27=748  p50=58  p51=28

    et le CONTENU le confirme : p2 est disjointe de p1, p27 ⊂ p26, p25 ∩ p26 = 720.

    D'où le coût relevé au WIP : parcourir les 51 pages analyse **20 258 blocs
    pour 1 528 certifications** (13×) en 248 s. La déduplication rendait le
    résultat correct — le défaut était le coût, pas la donnée.

    Les puissances de deux couvrent tout en lisant chaque élément UNE fois :
    vérifié contre le corpus des 51 pages, **6 requêtes, 1 528 blocs, ensembles
    IDENTIQUES**.

    Piège écarté au passage : le « pic » de 778 blocs à la page 26 n'est PAS le
    total de l'année (le WIP le croyait). Une première version se contentait donc
    de lire cette page — elle perdait **la moitié des certifications** sans que
    rien ne le signale. D'où la vérification ci-dessous, sur le TOTAL et non sur
    une page : le compte final doit tomber dans ]30×(P−1), 30×P], ce qu'un site
    paginé normalement (≤ 30 par page) ne peut pas atteindre dès que P ≥ 2.
    """
    rows_p1 = _parse_certifications_page(html_p1)
    par_page = len(rows_p1)
    if not par_page:
        return None

    vues, lignes = set(), []
    for page in _pages_couvrantes(nb_pages):
        if page == 1:
            rows = rows_p1
        else:
            try:
                rows = _parse_certifications_page(
                    _fetch(session, f"{_SNEP_BASE}page/{page}?{filtre}")
                )
            except requests.RequestException as e:
                safe_print(f"⚠️ {libelle} : page {page} inaccessible ({e}) — parcours complet")
                return None
            if not rows:
                # Sous le modèle mesuré, une page ≤ P rend au moins une tranche.
                # Vide = le site ne se comporte pas comme prévu : on abandonne
                # tout de suite plutôt que de dépenser les requêtes suivantes.
                safe_print(f"⚠️ {libelle} : page {page} sans bloc — parcours complet")
                return None
            time.sleep(random.uniform(DELAY_BETWEEN_REQUESTS, DELAY_BETWEEN_REQUESTS * 1.8))
        for row in rows:
            if row not in vues:
                vues.add(row)
                lignes.append(row)

    if par_page * (nb_pages - 1) < len(lignes) <= par_page * nb_pages:
        return lignes
    safe_print(
        f"⚠️ {libelle} : {len(lignes)} certifs collectées, hors de "
        f"]{par_page * (nb_pages - 1)}, {par_page * nb_pages}] — parcours complet"
    )
    return None


def _nouvelles_lignes(rows: list, existing_keys: set) -> list:
    """Lignes encore inconnues, `existing_keys` enrichie au passage.

    Partagée par les deux voies de `scrape_year` : la clé de dédup a déjà divergé
    une fois entre deux copies (cf. JOURNAL 2026-09-04), on ne la recopie plus.
    """
    nouvelles = []
    for row in rows:
        f = _champs(row)
        if len(f) < 7:
            continue
        key = _row_key(f)
        if key not in existing_keys:
            existing_keys.add(key)
            nouvelles.append(row)
    return nouvelles


def _norm_for_match(s: str) -> str:
    """Normalise pour comparaison : sans accents, en majuscules."""
    import unicodedata

    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.upper()


def _artist_matches(artist_field: str, query: str) -> bool:
    """Vrai si `query` apparaît comme MOT ENTIER dans le champ artiste
    (insensible casse/accents). Évite le bruit de sous-chaîne du filtre SNEP
    `?interprete=` (ex: 'IAM' qui matche WILLIAMS, LIAM, DIAM'S, IAMCHINO)."""
    q = _norm_for_match(query)
    if not q:
        return True
    return _re.search(r"\b" + _re.escape(q) + r"\b", _norm_for_match(artist_field)) is not None


class BilanAnnee(NamedTuple):
    """Ce qu'a donné le scrape d'une année, ET s'il est complet.

    Le compte d'ajouts ne pouvait pas distinguer « rien de nouveau » de « on
    s'est arrêté à la page 12 sur 51 » : les deux valaient 0, les deux appelants
    enchaînaient sur un ✅, et la fraîcheur était horodatée comme si l'année
    entière avait été relue. C'est la faute corrigée le même jour sur RIAA, où
    elle a coûté 14 h de scrape pour un corpus tronqué.

    `complete` est un booléen d'HONNÊTETÉ, pas de succès : une année sans
    nouveauté est complète, une année interrompue au premier timeout ne l'est
    pas même si elle a ramené 300 lignes.
    """

    ajoutees: int
    complete: bool
    motif: str = ""


def scrape_year(
    dest_path: Path, year: int, max_pages: int = 400, *, site: list | None = None
) -> BilanAnnee:
    """Scrape l'intégralité d'une année via le filtre serveur `?annee=YYYY`,
    page par page, et fusionne les nouveautés dans le CSV maître.

    C'est la brique de backfill / comblement de trous : contrairement au
    rattrapage incrémental (qui s'arrête à la 1re page déjà connue), on
    parcourt toutes les pages de l'année pour garantir la complétude.

    `site`, s'il est fourni, reçoit TOUTES les lignes lues quand l'année est
    complète — c'est la matière de `_reconcilier`, qui les jetait jusqu'au
    2026-09-14 après le calcul des nouveautés.

    Retourne un `BilanAnnee` : ce qui a été ajouté, et si l'année a VRAIMENT
    été parcourue jusqu'au bout. Les deux arrêts prématurés (coupure réseau,
    page sans bloc) conservent délibérément ce qui a été collecté — c'est bon,
    seulement partiel — mais ils le DISENT.
    """
    session = _get_session()
    header, existing_lines, existing_keys = _load_existing(dest_path)

    url1 = f"{_SNEP_BASE}?annee={year}"
    try:
        html = _fetch(session, url1)
    except requests.RequestException as e:
        safe_print(f"❌ Année {year} : page 1 inaccessible : {e}")
        return BilanAnnee(0, False, "page 1 inaccessible")

    nb_pages = _discover_last_page(html)

    # Voie rapide : les pages 1, 2, 4, 8… couvrent l'année entière parce que la
    # page N rend les tranches N..2N−1 (cf. `_lignes_de_lannee`). ~log₂(P)
    # requêtes au lieu de P, et chaque certification lue UNE fois.
    toutes = _lignes_de_lannee(session, year, html, nb_pages) if nb_pages <= max_pages else None
    if toutes is not None:
        new_lines = _nouvelles_lignes(toutes, existing_keys)
        _write_merged(dest_path, header, existing_lines, new_lines)
        safe_print(
            f"📅 Année {year} : {len(toutes)} certifs lues en "
            f"{len(_pages_couvrantes(nb_pages))} requêtes (sur {nb_pages} pages), "
            f"{len(new_lines)} nouvelle(s)"
        )
        if site is not None:
            site.extend(toutes)
        return BilanAnnee(len(new_lines), True)

    # Repli : parcours page à page, correct en toutes circonstances.
    last_page = min(nb_pages, max_pages)
    complete, motif = True, ""
    if nb_pages > max_pages:
        # Le plafond tronquait EN SILENCE : `min()` rabotait la dernière page et
        # personne n'en savait rien. Un plafond qu'on n'atteint jamais en
        # pratique doit quand même se dire — sinon il devient muet le jour où le
        # site change de pagination.
        complete = False
        motif = f"plafond de {max_pages} pages atteint ({nb_pages} annoncées)"
        safe_print(f"⚠️ Année {year} : {motif} — année TRONQUÉE")
    safe_print(f"📅 Année {year} : {last_page} page(s) à parcourir")

    new_lines = []
    toutes = []
    page = 1
    while page <= last_page:
        if page == 1:
            cur_html = html
        else:
            url = f"{_SNEP_BASE}page/{page}?annee={year}"
            try:
                cur_html = _fetch(session, url)
            except requests.RequestException as e:
                safe_print(f"❌ Année {year} page {page} : {e} — arrêt")
                complete, motif = False, f"coupure réseau page {page}/{last_page}"
                break

        rows = _parse_certifications_page(cur_html)
        if not rows:
            safe_print(f"⚠️ Année {year} page {page} : aucun bloc — arrêt")
            complete, motif = False, f"page {page}/{last_page} sans bloc"
            break

        toutes.extend(rows)
        page_nouvelles = _nouvelles_lignes(rows, existing_keys)
        new_lines.extend(page_nouvelles)

        safe_print(
            f"📄 {year} p{page}/{last_page} : {len(rows)} certifs, "
            f"{len(page_nouvelles)} nouvelle(s)"
        )
        page += 1
        if page <= last_page:
            time.sleep(random.uniform(DELAY_BETWEEN_REQUESTS, DELAY_BETWEEN_REQUESTS * 1.8))

    _write_merged(dest_path, header, existing_lines, new_lines)
    safe_print(f"🔀 Année {year} : {len(new_lines)} nouvelle(s) certification(s) fusionnée(s)")
    if complete and site is not None:
        site.extend(toutes)
    return BilanAnnee(len(new_lines), complete, motif)


def _ecarter_non_montrees(dest_path: Path, avant: set, site: list) -> int:
    """Retire du brut les lignes ARRIVÉES pendant ce run (absentes d'`avant`) que le
    site ne montre pas, et les garde dans `certif-.ecartees.csv` (local). L'export
    est un fichier que le site régénère : 330 lignes fausses le 2026-12-24 à 2 h 48,
    31 lignes justes à 3 h 25. Rend le nombre de lignes écartées.

    Sans brut antérieur (premier run), tout serait « arrivé » : rien n'est jugé."""
    if not avant:
        return 0
    header, lignes, _ = _load_existing(dest_path)
    arrivees = [
        ligne for ligne in lignes if len(f := _champs(ligne)) >= 7 and _row_key(f) not in avant
    ]
    refusees, non_verifiees = snep_vues.non_montrees(arrivees, site, _page_artiste)
    if not refusees and not non_verifiees:
        return 0
    ecartees = set(refusees) | set(non_verifiees)
    trace = dest_path.with_name(f"{dest_path.stem}.ecartees.csv")
    # La trace d'abord : une ligne ne quitte le brut qu'une fois écrite ailleurs.
    _, deja, _ = _load_existing(trace)
    _write_merged(trace, header, deja, sorted(ecartees - set(deja)))
    ecrire_texte_atomique(
        dest_path,
        "\ufeff" + "\n".join([header, *(x for x in lignes if x not in ecartees)]) + "\n",
    )
    safe_print(
        f"⛔ {len(ecartees)} ligne(s) de l'export écartée(s) : {len(refusees)} que le site ne "
        f"montre pas, {len(non_verifiees)} non vérifiable(s) — gardées dans {trace.name}"
    )
    return len(ecartees)


def _reconcilier(dest_path: Path, annees: list[int], site: list) -> int:
    """Ce que le site ne montre plus, sur les années lues ENTIÈREMENT.

    `toutes` était jeté après le calcul des nouveautés — la différence dans
    l'autre sens (local − site) est pourtant la seule façon de voir un retrait.
    Deux règles, toutes deux apprises en mesurant :

    - ne PAS conclure sur une année partielle : chaque page manquante
      « retirerait » trente lignes ;
    - confronter les années ENSEMBLE, contre l'UNION de ce que le site montre :
      le palier qui remplace un Or de 2024 est daté 2025 ou 2026. Année par
      année, le premier essai a marqué 250 retraits là où il y en a 8.

    Les paliers intermédiaires que le site efface en montant ne sont PAS des
    retraits (94 % des absences mesurées) : ils restent, c'est la valeur du
    magasin. Rend le nombre de lignes marquées retirées.
    """
    if not annees:
        return 0
    _, locales, _ = _load_existing(dest_path)
    suffixes = tuple(f"/{a}" for a in annees)
    de_ces_annees = [
        ligne
        for ligne in locales
        if len(f := _champs(ligne)) >= 7 and f[-1].strip().endswith(suffixes)
    ]
    r = snep_vues.reconcilier(de_ces_annees, site)
    candidates = len(r.retirees)
    # Le classement par année n'est pas fiable ligne à ligne (cache par page) :
    # chaque candidate est confrontée à la page filtrée par ARTISTE avant de
    # conclure — ~25 requêtes, pas 4 000.
    r = snep_vues.confirmer(r, de_ces_annees, _page_artiste)
    n = snep_vues.enregistrer(dest_path, r)
    safe_print(
        f"👁️ {', '.join(map(str, annees))} : {len(r.vues)} ligne(s) revue(s), "
        f"{len(r.remplacees)} palier(s) remplacé(s) par un supérieur (conservés), "
        f"{n} RETIRÉE(S) par le SNEP ({candidates} candidate(s) avant confirmation par artiste)"
    )
    return n


def _page_artiste(nom: str) -> list | None:
    """Tout ce que le site montre pour `?interprete=<nom>` ; None si inaccessible
    ou incomplet — une absence qu'on n'a pas pu vérifier n'est pas un retrait.

    Une page VIDE vaut None aussi : le nom vient du crédit LOCAL, et le SNEP
    réécrit ses crédits (« MAITRE GIMS » → « GIMS », « DISIZ LA PESTE » →
    « DISIZ », mesuré le 2026-09-17) — la page vide dit alors « ce crédit
    n'existe plus », pas « ces certifications ont disparu ». Le Diamant qui
    remplace l'Or de *Malheur, malheur* est en ligne sous le nouveau crédit ;
    seule une lecture des années ENSEMBLE le rapproche (même titre, même
    sortie), pas une recherche sous l'ancien nom.
    """
    time.sleep(random.uniform(DELAY_BETWEEN_REQUESTS, DELAY_BETWEEN_REQUESTS * 1.8))
    lignes = _lignes_artiste(nom, dire=lambda m: None)
    if lignes is None:
        safe_print(f"⚠️ Confirmation impossible pour « {nom} » — candidate laissée indécise")
    elif not lignes:
        safe_print(f"⚠️ Aucun bloc pour « {nom} » (crédit réécrit ?) — candidate laissée indécise")
        return None
    return lignes


# `scrape_recent_certifications` a été RETIRÉE le 2026-09-04. Elle s'arrêtait
# à la première page intégralement connue ; mesuré sur le site réel, elle
# rendait 0 là où le parcours complet des mêmes années trouvait 159
# certifications (le SNEP antidate — cf. `update_snep_database`).
# Supplantée par `scrape_year`, qui est exhaustive et déjà testée.


def _rebuild_canonical(source: str = "GLOBAL", *, partial: str = "") -> tuple[int, int]:
    """Régénère `certif_snep.csv` (+ meta) depuis le brut `certif-.csv` courant
    (fusion accumulante) et rafraîchit le matcher unifié. Retourne (nb lignes
    avant, nb lignes après)."""
    from src.utils.cert_matcher import reset_cert_matcher
    from src.utils.snep_build import read_canonical_csv, rebuild

    snep = Path(DATA_PATH) / "certifications" / "snep"
    csv_path = snep / "certif_snep.csv"
    before = len(read_canonical_csv(csv_path)) if csv_path.exists() else 0
    brut = snep / "certif-.csv"
    after = rebuild(
        brut,
        csv_path,
        snep / "certif_snep.meta.json",
        source=source,
        partial=partial,
    )
    reset_cert_matcher()
    return before, after


#: Années relues ENTIÈREMENT à chaque mise à jour nominale.
_ANNEES_RELUES = 3


def _years_to_scrape(today: datetime | None = None) -> list[int]:
    """Années à parcourir lors d'une mise à jour nominale : la courante et les
    deux précédentes.

    L'année courante seule ne suffisait pas (jusqu'au 2026-09-14 : la courante,
    plus la précédente en janvier-février). Le SNEP ANTIDATE bien au-delà de
    deux mois — 26 certifications de 2024 sont apparues sur le site après notre
    dernier passage (FAUVE, Stromae, Booba, constats d'octobre-novembre 2024) —
    et surtout, seule une année relue entièrement permet de voir ce que le site
    a RETIRÉ (`snep_vues`). Six requêtes par année : trois années coûtent 45 s.
    """
    today = today or datetime.now()
    return [today.year - i for i in range(_ANNEES_RELUES)]


def update_snep_database():
    """Met à jour le CSV canonique avec le dernier export + scraping du site."""
    # Le brut d'avant l'export : ce qui n'y est pas devra être vu sur le site.
    _, _, avant = _load_existing(Path(DATA_PATH) / "certifications" / "snep" / "certif-.csv")

    # 1. Télécharger le dernier export CSV (fenêtre partielle, fusionné à l'historique)
    csv_path = download_latest_snep_csv()

    if not csv_path:
        safe_print("❌ Impossible de mettre à jour : pas de fichier CSV disponible")
        return False

    # 2. Scraper le site pour combler les trous de l'export, ANNÉE COMPLÈTE.
    #
    # Jusqu'au 2026-09-04 on appelait ici `scrape_recent_certifications`, qui
    # s'arrêtait à la première page dont aucune ligne n'était nouvelle. Mesuré
    # sur le site réel : ce passage rendait 0 alors qu'un parcours exhaustif des
    # deux mêmes années trouvait **159 certifications**. Le SNEP ANTIDATE — une
    # certification publiée aujourd'hui porte une date de constat ancienne et
    # atterrit au milieu du classement, jamais en tête. Le profil relevé sur 2026
    # est sans appel : 0 sur les pages 10 à 14, puis 150 nouvelles sur les pages
    # 15 à 18. Aucun seuil « N pages connues d'affilée » ne survit à un trou de
    # cinq pages ; seul le parcours complet de l'année est correct.
    annees = _years_to_scrape()
    safe_print(f"\n🌐 Scraping SNEP, année(s) complète(s) : {', '.join(map(str, annees))}...")
    incompletes: list[str] = []
    completes: list[int] = []
    site: list[str] = []
    for annee in annees:
        try:
            bilan = scrape_year(csv_path, annee, site=site)
            safe_print(
                f"🔀 Année {annee} : {bilan.ajoutees} certification(s) ajoutée(s) depuis le site"
            )
            if bilan.complete:
                completes.append(annee)
            else:
                incompletes.append(f"{annee} ({bilan.motif})")
        except (
            requests.RequestException,
            AttributeError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
        ) as e:
            safe_print(f"⚠️ Scraping {annee} impossible ({e}) — on continue avec l'export")
            incompletes.append(f"{annee} ({type(e).__name__})")

    _ecarter_non_montrees(csv_path, avant, site)
    _reconcilier(csv_path, completes, site)
    safe_print("\n📄 Régénération du CSV canonique (clean)...")
    total_before, total_after = _rebuild_canonical(source="GLOBAL", partial="; ".join(incompletes))

    safe_print("\n📊 Résumé :")
    safe_print(f"  • Certifications avant : {total_before}")
    safe_print(f"  • Certifications après : {total_after}")
    safe_print(f"  • Nouvelles/mises à jour : {total_after - total_before}")
    if incompletes:
        # Un ✅ sur une année qu'on n'a pas fini de lire, c'est le défaut RIAA :
        # le prochain run repartira de cette fraîcheur comme si tout était vu.
        safe_print(
            f"\n⚠️ MISE À JOUR PARTIELLE — année(s) non terminée(s) : {', '.join(incompletes)}"
        )
        safe_print("   Relancer pour ces années (`--backfill AAAA`) : le corpus est incomplet.")
        return False
    safe_print("\n✅ MISE À JOUR TERMINÉE")
    return True


def check_for_updates():
    """Vérifie s'il y a de nouvelles certifications disponibles"""
    safe_print("🔍 Vérification des mises à jour...")

    # Cette fonction pourrait comparer les dates ou le contenu
    # Pour l'instant, elle lance simplement la mise à jour
    return update_snep_database()


def schedule_monthly_update() -> bool:
    """Programme une mise à jour mensuelle (à utiliser avec cron ou task scheduler)"""
    import logging

    # Configuration du logging pour le mode automatique
    log_file = Path(DATA_PATH) / "certifications" / "snep" / "update_log.txt"
    from src.utils.logger import ajouter_journal_fichier

    ajouter_journal_fichier(log_file)

    logging.info("=" * 50)
    logging.info("Début de la mise à jour mensuelle programmée")

    success = False
    try:
        success = update_snep_database()
        if success:
            logging.info("✅ Mise à jour réussie")
        else:
            logging.error("❌ Échec de la mise à jour")
    except Exception:
        logging.exception("❌ Erreur lors de la mise à jour")

    logging.info("Fin de la mise à jour mensuelle")
    logging.info("=" * 50)
    return success


def _lignes_artiste(nom: str, *, dire=safe_print) -> list[str] | None:
    """TOUT ce que le site montre pour `?interprete=<nom>`, en lignes CSV (sans
    en-tête), ou None si la lecture n'a pas pu aller au bout.

    UNE route pour la recherche par artiste et la confirmation des retraits,
    et c'est la mécanique des pages, pas l'export : mesuré le 2026-09-17,
    **l'export CSV du filtre est plafonné aux blocs de la page qui l'a généré**
    (30 lignes pour NINHO, 147 en base) et son nom de fichier est partagé
    (`certif-ninho_.csv`), donc rendu périmé par le chargement suivant. La
    recherche par artiste était TRONQUÉE à 30 depuis toujours pour un artiste
    prolifique, et la confirmation des retraits « confirmait » tout ce qui
    vivait au-delà de la page 1 (35 des 153 marques d'un backfill 1987-2026).
    Les pages, elles, suivent le modèle `LIMIT 30N` de `_lignes_du_filtre` :
    ~log₂(P) requêtes, et un parcours page à page en repli.
    """
    from urllib.parse import quote

    session = _get_session()
    filtre = f"interprete={quote(nom)}"
    libelle = f"« {nom} »"
    dire(f"🌐 {_SNEP_BASE}?{filtre}")
    try:
        html = _fetch(session, f"{_SNEP_BASE}?{filtre}")
    except requests.RequestException as e:
        dire(f"❌ Page artiste inaccessible : {e}")
        return None
    if sans_resultat(html):
        dire(f"∅ Le SNEP répond « aucun résultat » pour {libelle}")
        return []
    nb_pages = _discover_last_page(html)
    lignes = _lignes_du_filtre(session, filtre, html, nb_pages, libelle=libelle)
    if lignes is not None:
        return lignes

    # Repli : page à page, correct en toutes circonstances — mais une page
    # manquante rend le tout None : un listing partiel ferait des retraits.
    vues, lignes = set(), []
    for page in range(1, nb_pages + 1):
        if page > 1:
            time.sleep(random.uniform(DELAY_BETWEEN_REQUESTS, DELAY_BETWEEN_REQUESTS * 1.8))
            try:
                html = _fetch(session, f"{_SNEP_BASE}page/{page}?{filtre}")
            except requests.RequestException as e:
                dire(f"❌ {libelle} page {page}/{nb_pages} : {e} — abandon")
                return None
        for row in _parse_certifications_page(html):
            if row not in vues:
                vues.add(row)
                lignes.append(row)
    if not lignes:
        # Ni bloc ni « aucun résultat » : la page n'est pas celle qu'on sait lire.
        # Rendre [] ferait conclure qu'un artiste n'est pas certifié en France.
        dire(f"❌ {libelle} : page sans certification NI message « aucun résultat » — gabarit ?")
        return None
    return lignes


#: Message que le site rend À LA PLACE des blocs quand le filtre ne trouve rien
#: (relevé le 2026-10-01 sur `?interprete=Lucio Bukowski` ; fixture
#: `tests/fixtures/snep/artiste_sans_resultat.html`).
_SANS_RESULTAT_RE = _re.compile(r"aucun\s+r[ée]sultat\s+ne\s+correspond", _re.I)


def sans_resultat(html: str) -> bool:
    """La page porte-t-elle le constat « aucun résultat » du SNEP ?

    Seul ce message autorise à conclure qu'un artiste n'a AUCUNE certification
    en France ; une page vide sans lui est un échec de lecture.
    """
    return bool(_SANS_RESULTAT_RE.search(html or ""))


def fetch_artist_certifications(artist_name: str) -> Verdict:
    """
    Récupère TOUTES les certifications d'un artiste via le filtre ?interprete=
    du site SNEP (les pages, pas l'export — cf. `_lignes_artiste`), les
    fusionne dans le CSV maître et réimporte en base.

    Rend un `Verdict` : une absence (« aucun résultat », ou seulement des
    homonymes écartés par le filtre mot entier) n'est PAS un échec.
    """
    safe_print("=" * 60)
    safe_print(f"CERTIFICATIONS SNEP — ARTISTE : {artist_name}")
    safe_print("=" * 60)

    export = _lignes_artiste(artist_name)
    if export is None:
        return Verdict(artist_name, Issue.ECHEC, motif="pages du SNEP non lues")
    if not export:
        return Verdict(artist_name, Issue.ABSENT, motif="« aucun résultat » sur snepmusique.com")
    safe_print(f"✅ {len(export)} certification(s) renvoyée(s) par le SNEP")
    lines = [_CSV_HEADER, *export]

    # Filtre mot-entier : le SNEP fait un `contains` sur ?interprete=, donc
    # 'IAM' ramène aussi WILLIAMS, LIAM, DIAM'S… On ne garde que les lignes où
    # l'artiste correspond réellement au terme recherché (comme mot entier).
    header_line = lines[0]
    kept = [header_line]
    dropped = 0
    for line in lines[1:]:
        if not line.strip():
            continue
        artist_field = line.split(";")[0]
        if _artist_matches(artist_field, artist_name):
            kept.append(line)
        else:
            dropped += 1
    content = "\n".join(kept) + "\n"
    lines = kept
    safe_print(
        f"🔎 Filtre mot entier '{artist_name}' : "
        f"{len(kept) - 1} gardée(s), {dropped} bruit écarté(s)"
    )
    if len(kept) <= 1:
        # Le SNEP a répondu, mais seulement avec des homonymes partiels
        # (« IAM » → WILLIAMS) : c'est une absence sous CE nom, pas une panne.
        return Verdict(
            artist_name,
            Issue.ABSENT,
            motif=f"{dropped} ligne(s) d'autres artistes, aucune à ce nom exact",
        )

    # 4. Fusionner dans le CSV maître
    dest_path = Path(DATA_PATH) / "certifications" / "snep" / "certif-.csv"
    import os
    import tempfile

    fd, tmp_name = tempfile.mkstemp(suffix=".csv")
    os.close(fd)  # Windows : fermer le descripteur sinon unlink échoue (WinError 32)
    tmp = Path(tmp_name)
    tmp.write_text(content, encoding="utf-8")
    try:
        if dest_path.exists():
            # _merge_csv_history écrit l'union (historique + nouveau) dans le 2e arg
            shutil.copy2(dest_path, tmp.with_suffix(".hist"))
            added = _merge_csv_history(tmp.with_suffix(".hist"), tmp)
            if added:
                cert_store.sauvegarder(dest_path)
                cert_store.poser_fichier(tmp, dest_path)
            tmp.with_suffix(".hist").unlink(missing_ok=True)
        else:
            cert_store.poser_fichier(tmp, dest_path)
            added = len(lines) - 1
    finally:
        tmp.unlink(missing_ok=True)
    safe_print(f"🔀 {added} nouvelle(s) certification(s) ajoutée(s) au CSV maître")

    # 5. Régénérer le CSV canonique (récupération ARTISTE), s'il a de quoi changer
    from src.utils.snep_build import FICHIER_FIXES, read_canonical_csv, write_meta

    snep = dest_path.parent
    clean = snep / "certif_snep.csv"
    if not added and cert_store.a_jour(
        clean, dest_path, snep_vues.chemin_sidecar(dest_path), snep / FICHIER_FIXES
    ):
        write_meta(snep / "certif_snep.meta.json", "ARTIST", len(read_canonical_csv(clean)))
        safe_print("✅ Clean déjà à jour")
        return Verdict(artist_name, Issue.CERTIFIE, lignes=len(kept) - 1, motif="0 nouvelle(s)")
    safe_print("\n📄 Régénération du CSV canonique (clean)...")
    _, after = _rebuild_canonical(source="ARTIST")
    safe_print(f"✅ Clean régénéré : {after} certification(s)")
    return Verdict(artist_name, Issue.CERTIFIE, lignes=len(kept) - 1, motif=f"{added} nouvelle(s)")


def backfill_years(years) -> BilanAnnee:
    """Scrape intégralement une ou plusieurs années (filtre ?annee=) dans le
    CSV maître puis réimporte en base. Brique de comblement de trous.
    """
    dest_path = Path(DATA_PATH) / "certifications" / "snep" / "certif-.csv"
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    safe_print("=" * 60)
    safe_print(f"BACKFILL SNEP — année(s) : {', '.join(str(y) for y in years)}")
    safe_print("=" * 60)

    total = 0
    incompletes: list[str] = []
    completes: list[int] = []
    site: list[str] = []
    for y in years:
        bilan = scrape_year(dest_path, int(y), site=site)
        total += bilan.ajoutees
        if bilan.complete:
            completes.append(int(y))
        else:
            incompletes.append(f"{y} ({bilan.motif})")

    _reconcilier(dest_path, completes, site)
    safe_print("\n📄 Régénération du CSV canonique (clean)...")
    _rebuild_canonical(source="SCRAPE", partial="; ".join(incompletes))
    if incompletes:
        safe_print(f"⚠️ Backfill PARTIEL : {total} ajoutée(s), mais {', '.join(incompletes)}")
        safe_print("   Relancer ces années — le corpus est incomplet.")
        return BilanAnnee(total, False, "; ".join(incompletes))
    safe_print(f"✅ Backfill terminé : {total} nouvelle(s) certification(s) au total")
    return BilanAnnee(total, True)


def main() -> int:
    """Point d'entrée principal du script. Rend le CODE DE SORTIE.

    Il n'y en avait AUCUN : `main()` appelait ses entrées et jetait ce qu'elles
    rendaient, si bien que le processus sortait en 0 en toutes circonstances —
    y compris quand `update_snep_database` venait de rendre False sur une année
    lue à moitié. Or la GUI ne décide QUE sur ce code : elle affichait
    « ✅ Mise à jour SNEP réussie » sur un corpus tronqué. Les trois autres
    organismes rendaient déjà un code honnête ; SNEP était le seul à ne pas le
    faire, et cela annulait tout son travail de complétude en amont.
    """
    import argparse

    parser = argparse.ArgumentParser(description="Mise à jour automatique des certifications SNEP")
    parser.add_argument(
        "--update", action="store_true", help="Télécharger et importer les dernières certifications"
    )
    parser.add_argument(
        "--check", action="store_true", help="Vérifier s'il y a des mises à jour disponibles"
    )
    parser.add_argument(
        "--scheduled",
        action="store_true",
        help="Mode automatique pour tâche planifiée (cron/scheduler)",
    )
    parser.add_argument(
        "--artist",
        type=str,
        action="append",
        default=None,
        metavar="NOM",
        help="Récupérer le CSV complet d'un artiste (filtre ?interprete=) et le fusionner. "
        "RÉPÉTABLE : un membre de groupe est crédité sous son nom ET sous celui "
        "du groupe, les deux se cherchent donc en une fois",
    )
    parser.add_argument(
        "--year",
        type=int,
        action="append",
        default=None,
        metavar="AAAA",
        help="Backfill complet d'une année via ?annee= (répétable, ex: --year 2025 --year 2026)",
    )

    args = parser.parse_args()

    if args.year:
        return 0 if backfill_years(args.year).complete else 1
    if args.artist:
        # Chaque nom est tenté ; un ÉCHEC rend le code non nul, une absence non
        # (« aucun résultat » est une réponse) — même règle sur les trois sources.
        code, bilan = conclure([fetch_artist_certifications(nom) for nom in args.artist])
        safe_print(bilan)
        return code
    if args.scheduled:
        # Mode silencieux pour les tâches planifiées
        return 0 if schedule_monthly_update() else 1
    if args.check:
        return 0 if check_for_updates() else 1
    if not args.update:
        # Par défaut, lancer la mise à jour
        safe_print("💡 Conseil : Utilisez --help pour voir toutes les options\n")
    return 0 if update_snep_database() else 1


if __name__ == "__main__":
    # Ce script tourne en SOUS-PROCESSUS (dialog certifs de la GUI) : sans ce
    # branchement, son usage de la source serait compté nulle part. La base est
    # la même, les compteurs se rejoignent donc dans les mêmes tables.
    with usage_repository.script_scope(Flow.CERTS):
        sys.exit(main())
# fin — scraper SNEP : parser BS4 par sélecteurs + backfill par année (?annee=)
