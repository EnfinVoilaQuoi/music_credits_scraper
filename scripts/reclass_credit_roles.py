"""Rejoue la traduction des rôles (`credit_roles`) sur les crédits déjà en base.

    python scripts/reclass_credit_roles.py                    # à blanc (défaut)
    python scripts/reclass_credit_roles.py --apply            # backup + journal + écriture
    python scripts/reclass_credit_roles.py --base copie.db    # sur une autre base
    python scripts/reclass_credit_roles.py --defaire <journal.json> [--apply]

Les tables de rôles grossissent et se corrigent ; un crédit garde le rôle que la
table donnait le jour de sa lecture. Le script ne duplique AUCUNE correspondance :
il rejoue la table de la SOURCE de chaque ligne, sans réseau, d'après son libellé.

- **Discogs** : le disque de la fiche (`tracks.discogs_id`) est relu au brut et ses
  crédits pour la piste (place notée par le run) refont les rôles des personnes
  que Discogs crédite DÉJÀ — un libellé donne un crédit par rôle. Une personne
  absente de la fiche n'y entre pas. Disque absent du brut : seuls les `Other`,
  qui ont gardé leur libellé, se reclassent, sauf ceux que Discogs attache à des
  pistes (rien ne dit que celle-ci en fait partie).
- **Genius** : un `Other` porte son libellé. Un rôle FAUX n'en porte pas
  (« Vocal Editor » rangé en Vocals) : les libellés qui ont changé de rôle
  (`ANCIENS`) sont relus dans la réponse de l'API gardée au brut.
- Les autres sources : les `Other`, par leur libellé.

`role_detail` ne reste que pour un `Other`, comme à la lecture : un libellé gardé
sous un vrai rôle ferait dédoubler la ligne à la lecture suivante. Un crédit qui
rejoint une ligne existante s'y fond, sa source en confirmation. Le journal
(`data/diagnostics/reclass_credits_<date>.json`) garde les lignes d'avant et
d'après : `--defaire` les échange. Les graphies fondues et l'héritage recalculé
ensuite n'y sont pas : pour eux, c'est la sauvegarde qui rend l'état d'avant.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from sqlalchemy import text

from src.models.track import Credit, Track
from src.utils.credit_roles import map_role, roles_discogs, roles_topic
from src.utils.credit_sources import lignes_de_credit, retirer_source
from src.utils.discogs_positions import concerne_la_piste

#: Libellé Genius → le rôle que l'ancienne table lui donnait, à tort (2026-12-23).
#: Ce rôle-là n'a pas gardé son libellé : il se cherche au brut.
ANCIENS: dict[str, str] = {
    "Engineered At": "Engineer",
    "Post Producer": "Producer",
    "Assistant Producer": "Producer",
    "Assistant Post Producer": "Producer",
    "Additional Engineering": "Engineer",
    "Vocal Editor": "Vocals",
    "Vocal Arranger": "Vocals",
    "Vocal Effects": "Vocals",
    "Vocal Programmer": "Vocals",
    "Vocal Director": "Vocals",
    "Additional Vocal Production": "Additional Vocals",
    "Background Vocal Arranger": "Background Vocals",
    "Video Casting Director": "Video Director",
    "Video Art Director": "Video Director",
    "Video Assistant Director": "Video Director",
    "Video 1st Assistant Director": "Video Director",
    "Video 2nd Assistant Director": "Video Director",
    "Video Production Director": "Video Director",
    "Video Director Crew": "Video Director",
    "Video Sound Editor": "Video Editor",
}

_GENIUS = ("genius", "genius_api")


def _cle(c) -> tuple[str, str, str]:
    role = c.role if isinstance(c.role, str) else c.role.value
    return c.name, role, c.role_detail or ""


def roles_du_libelle(source: str | None, libelle: str) -> list[tuple[str, str | None]]:
    """PUR. Les `(rôle, détail)` que la source donne AUJOURD'HUI à ce libellé."""
    if source == "discogs":
        return [(r.value, d) for r, d in roles_discogs(libelle)]
    if source in ("youtube_topic", "youtube_clip"):
        return [(r.value, d) for r, d in roles_topic(libelle)]
    role = map_role(libelle).value
    return [(role, libelle if role == "Other" else None)]


def credits_du_disque(release: dict, position: str | None) -> dict[str, dict[tuple, str | None]]:
    """PUR. `{nom: {(rôle, détail): pistes}}` que le run poserait pour la piste."""
    par_nom: dict[str, dict[tuple, str | None]] = defaultdict(dict)
    for credit in release.get("extraartists") or []:
        nom, pistes = credit.get("name"), credit.get("tracks")
        if nom and concerne_la_piste(pistes, position):
            for role in roles_du_libelle("discogs", credit.get("role") or "Unknown"):
                par_nom[nom].setdefault(role, pistes)
    return dict(par_nom)


def _deplacer(credits: list, credit, source: str, cibles: dict[tuple, str | None]) -> list:
    """La `source` quitte `credit` et donne les `cibles` `{(rôle, détail): pistes}`
    à sa place (les autres sources de la ligne y restent)."""
    nom, ident = credit.nom_selon(source), credit.genius_artist_id
    ouvrage = Track(title="")
    i = credits.index(credit)
    ouvrage.credits = credits[:i] + retirer_source([credit], source) + credits[i + 1 :]
    for (role, detail), pistes in cibles.items():
        ouvrage.add_credit(
            Credit(
                name=nom,
                role=role,
                role_detail=detail,
                tracks=pistes,
                source=source,
                genius_artist_id=ident,
            )
        )
    return ouvrage.credits


def rejouer(credits: list, disque: dict | None, libelles: dict[str, set[str]]) -> list:
    """PUR (les crédits reçus sont modifiés sur place). Les crédits d'une fiche,
    rôles rejoués. `disque` : `credits_du_disque` ; `libelles` : `{nom: libellés}`
    de la page Genius."""
    disque = disque or {}
    # Discogs, personne par personne : le disque refait tous ses rôles.
    for nom in sorted({c.nom_selon("discogs") for c in credits if "discogs" in c.sources}):
        voulus = disque.get(nom)
        if not voulus:
            continue
        lignes = [c for c in credits if "discogs" in c.sources and c.nom_selon("discogs") == nom]
        manquants = {
            r: p for r, p in voulus.items() if r not in {(c.role, c.role_detail) for c in lignes}
        }
        for c in lignes:
            if (c.role, c.role_detail) not in voulus:
                credits = _deplacer(credits, c, "discogs", {})
        if manquants:
            porteur = Credit(name=nom, role="Other", source="discogs")
            credits = _deplacer([*credits, porteur], porteur, "discogs", manquants)
    for c in list(credits):
        if not any(c is x for x in credits):
            continue
        for source in sorted(c.sources):
            if source == "discogs" and c.nom_selon(source) in disque:
                continue
            nom = c.nom_selon(source)
            cibles: dict[tuple, str | None] = {}
            if c.role == "Other" and c.role_detail:
                if source == "discogs" and (c.tracks or "").strip():
                    continue
                cibles = dict.fromkeys(roles_du_libelle(source, c.role_detail), c.tracks)
            elif source in _GENIUS:
                page = libelles.get(nom, set())
                faux = sorted(lib for lib in page if ANCIENS.get(lib) == c.role)
                if faux:
                    cibles = {r: None for lib in faux for r in roles_du_libelle(source, lib)}
                    if any(map_role(lib).value == c.role for lib in page):
                        cibles[(c.role, None)] = c.tracks
            if not cibles and c.role != "Other" and c.role_detail:
                cibles = {(c.role, None): c.tracks}
            if cibles and list(cibles) != [(c.role, c.role_detail)]:
                credits = _deplacer(credits, c, source, cibles)
                if not any(c is x for x in credits):
                    break
    return credits


def _etat(c) -> dict:
    role = c.role if isinstance(c.role, str) else c.role.value
    return {
        "name": c.name,
        "role": role,
        "role_detail": c.role_detail,
        "tracks": c.tracks,
        "source": c.source,
        "confirmations": sorted(c.confirmations),
        "graphies": dict(c.graphies),
        "genius_artist_id": c.genius_artist_id,
    }


def _credit(etat: dict) -> Credit:
    return Credit(**{**etat, "confirmations": frozenset(etat["confirmations"])})


def lire_base(dm) -> tuple[dict[int, list[Credit]], dict[int, dict]]:
    """`({track_id: crédits}, {track_id: genius_id, discogs_id, place, titre})`."""
    with dm.engine.connect() as conn:
        rows = conn.execute(
            text("SELECT * FROM credits WHERE name IS NOT NULL ORDER BY id")
        ).mappings()
        rows = rows.all()
        fiches = {
            r["id"]: dict(r)
            for r in conn.execute(
                text(
                    "SELECT t.id, t.title, t.genius_id, t.discogs_id, a.name AS artiste, "
                    "(SELECT o.value FROM observations o WHERE o.track_id = t.id "
                    "AND o.field = 'discogs_position' AND o.source = 'discogs') AS position "
                    "FROM tracks t JOIN artists a ON a.id = t.artist_id"
                )
            ).mappings()
        }
    par_fiche: dict[int, list[Credit]] = defaultdict(list)
    for r, (_i, c) in zip(rows, lignes_de_credit(rows), strict=True):
        par_fiche[r["track_id"]].append(c)
    return par_fiche, fiches


def lecteur(source: str, url: str, chemin: Path | None):
    """`identifiant → dict | None`, la dernière réponse gardée au brut."""
    from src.persistence import brut

    memoire: dict = {}

    def lire(identifiant):
        if identifiant not in memoire:
            corps = brut.corps_gardes(source, url.format(identifiant), chemin)
            try:
                memoire[identifiant] = json.loads(corps[-1]) if corps else None
            except ValueError:
                memoire[identifiant] = None
        return memoire[identifiant]

    return lire


def libelles_de_la_page(reponse: dict | None) -> dict[str, set[str]]:
    """PUR. `{nom: libellés}` des crédits d'une réponse `GET /songs/{id}`. Les
    producteurs du morceau ont leur champ à part : un « Post Producer » qui le
    produit AUSSI reste producteur."""
    song = ((reponse or {}).get("response") or {}).get("song") or {}
    par_nom: dict[str, set[str]] = defaultdict(set)
    for groupe in song.get("custom_performances") or []:
        for a in groupe.get("artists") or []:
            par_nom[(a.get("name") or "").strip()].add((groupe.get("label") or "").strip())
    for a in song.get("producer_artists") or []:
        par_nom[(a.get("name") or "").strip()].add("Producer")
    return dict(par_nom)


def calculer(dm, chemin_brut: Path | None) -> tuple[dict, dict, Counter]:
    """`({track_id: (retirer, ajouter)}, fiches, bilan)`. Lecture seule."""
    par_fiche, fiches = lire_base(dm)
    disque_de = lecteur("discogs", "https://api.discogs.com/releases/{}", chemin_brut)
    page_de = lecteur(
        "genius_api", "https://api.genius.com/songs/{}?text_format=plain", chemin_brut
    )
    # Les sœurs s'échangent leurs crédits : le disque de l'une vaut pour toutes.
    disques: dict = defaultdict(set)
    for f in fiches.values():
        if f["discogs_id"]:
            disques[f["genius_id"] or -f["id"]].add((str(f["discogs_id"]), f["position"]))
    anciens = set(ANCIENS.values())
    changements, bilan = {}, Counter()
    for tid, credits in par_fiche.items():
        fiche = fiches.get(tid)
        if fiche is None:
            continue
        disque: dict = {}
        if any("discogs" in c.sources for c in credits):
            for did, position in sorted(
                disques[fiche["genius_id"] or -tid], key=lambda d: (d[0], d[1] or "")
            ):
                release = disque_de(did)
                bilan["disque lu au brut" if release else "disque absent du brut"] += 1
                for nom, roles in credits_du_disque(release or {}, position).items():
                    for role, pistes in roles.items():
                        disque.setdefault(nom, {}).setdefault(role, pistes)
        libelles = {}
        if fiche["genius_id"] and any(
            c.role in anciens and set(_GENIUS) & set(c.sources) for c in credits
        ):
            libelles = libelles_de_la_page(page_de(fiche["genius_id"]))
        avant = {_cle(c): _etat(c) for c in credits}
        restes: dict[tuple, Credit] = {}
        for c in rejouer(credits, disque, libelles):
            # Une source partie rend son nom à une autre, qui a peut-être sa ligne.
            if _cle(c) in restes:
                restes[_cle(c)].confirmer_par(c)
            else:
                restes[_cle(c)] = c
        apres = {k: _etat(c) for k, c in restes.items()}
        if avant != apres:
            changements[tid] = (
                [_credit(e) for k, e in avant.items() if apres.get(k) != e],
                [_credit(e) for k, e in apres.items() if avant.get(k) != e],
            )
    return changements, fiches, bilan


def rapport(changements: dict, fiches: dict, bilan: Counter) -> None:
    for libelle, n in sorted(bilan.items()):
        print(f"  {libelle} : {n}")
    perdus, gagnes = Counter(), Counter()
    for retirer, ajouter in changements.values():
        a, b = {_cle(c) for c in retirer}, {_cle(c) for c in ajouter}
        for _n, role, detail in a - b:
            perdus[f"Other / {detail}" if role == "Other" else role] += 1
        for _n, role, detail in b - a:
            gagnes[f"Other / {detail}" if role == "Other" else role] += 1
    print(f"\n{len(changements)} fiche(s) changée(s)")
    print(f"\nLignes en moins ({sum(perdus.values())}) :")
    for k, n in perdus.most_common(45):
        print(f"  {n:6}  {k}")
    print(f"\nLignes en plus ({sum(gagnes.values())}) :")
    for k, n in gagnes.most_common(60):
        print(f"  {n:6}  {k}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    parser.add_argument("--brut", type=Path, help="autre brut que data/brut/brut.db")
    parser.add_argument("--defaire", type=Path, help="journal d'un passage à défaire")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.services import heritage_perime
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager
    from src.utils.logger import configurer_journaux

    configurer_journaux()
    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")

    if args.defaire:
        lu = json.loads(args.defaire.read_text(encoding="utf-8"))
        changements = {
            int(tid): ([_credit(e) for e in c["apres"]], [_credit(e) for e in c["avant"]])
            for tid, c in lu.items()
        }
        print(f"{len(changements)} fiche(s) à rétablir d'après {args.defaire}")
    else:
        changements, fiches, bilan = calculer(dm, args.brut)
        rapport(changements, fiches, bilan)
    if not args.apply:
        print("\n(à blanc — relancer avec --apply pour écrire)")
        return 0
    sauvegarde = (
        DatabaseBackupManager(
            db_path=str(dm.db_path), backup_dir=str(Path(dm.db_path).parent / "backups")
        )
        if args.base
        else get_backup_manager()
    )
    backup = sauvegarde.create_backup("before_reclass_credit_roles")
    if not backup:
        print("❌ Backup impossible — abandon (règle projet : jamais d'écriture sans backup).")
        return 1
    print(f"💾 Backup : {backup}")
    if not args.defaire:
        journal = Path(dm.db_path).parent / "diagnostics"
        journal.mkdir(parents=True, exist_ok=True)
        journal /= f"reclass_credits_{datetime.now():%Y%m%d_%H%M%S}.json"
        journal.write_text(
            json.dumps(
                {
                    tid: {"avant": [_etat(c) for c in r], "apres": [_etat(c) for c in a]}
                    for tid, (r, a) in changements.items()
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        print(f"📒 Journal : {journal}")
    retires, ajoutes = dm.remplacer_credits(changements)
    print(f"✅ {retires} ligne(s) retirée(s), {ajoutes} ajoutée(s)")
    if not args.defaire:
        print(f"✅ {dm.reclasser_credits_d_album()} crédit(s) d'album reclassé(s)")
        print(f"✅ {dm.fondre_graphies_credits(changements)} graphie(s) fondue(s)")
        n = heritage_perime.retirer_heritages_perimes(dm)
        print(f"✅ héritage recalculé : {n} crédit(s) hérité(s) sans source retiré(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
