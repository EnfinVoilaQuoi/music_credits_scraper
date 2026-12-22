"""Reprend les crédits YouTube Topic rangés « Other » SANS libellé (revue du
2026-12-22, C3 : 4 370 lignes, 1 204 fiches) en relisant la description gardée au
brut avec le lecteur d'aujourd'hui (`parse_description_topic`).

    python scripts/reprendre_credits_topic.py                 # à blanc (défaut)
    python scripts/reprendre_credits_topic.py --apply         # backup + écriture
    python scripts/reprendre_credits_topic.py --base copie.db # sur une autre base

« Composer Lyricist: X » devient deux rôles, un libellé inconnu reste « Other »
AVEC son libellé, une personne déjà créditée au même rôle est CONFIRMÉE. Une
ligne que le lecteur ne produit plus (interprète, titre de disque) part, si la
description la montre ; sans description, rien ne bouge (listé). Aucun réseau.
"""

import argparse
import collections
import json
import sys
from pathlib import Path

SOURCE_TOPIC = "youtube_topic"


def sans_libelle(credit) -> bool:
    from src.models import CreditRole

    return (
        credit.source == SOURCE_TOPIC and credit.role is CreditRole.OTHER and not credit.role_detail
    )


def plan(credits, descriptions, artiste: str | None) -> dict:
    """PUR. Ce que devient chaque crédit sans libellé d'une fiche :
    `{retirer: [noms], ajouter: [Credit], confirmer: [(crédit présent, Credit)],
    laisses: [noms]}`. `descriptions` : les Topic de la fiche, la plus sûre
    d'abord ; un nom se lit dans la PREMIÈRE qui le montre."""
    from src.services.credits import _cle_youtube
    from src.utils.credits_description import parse_description_topic

    a_reprendre = [c for c in credits if sans_libelle(c)]
    vus = {_cle_youtube(c, artiste): c for c in credits if not sans_libelle(c)}
    lues = [(d, parse_description_topic(d) or []) for d in descriptions]
    rendu = {"retirer": [], "ajouter": [], "confirmer": [], "laisses": []}
    for nom in dict.fromkeys(c.name for c in a_reprendre):
        lue = next(((d, cs) for d, cs in lues if _montre(d, nom)), None)
        if lue is None:
            rendu["laisses"].append(nom)
            continue
        rendu["retirer"].append(nom)
        for c in lue[1]:
            if c.name != nom:
                continue
            cle = _cle_youtube(c, artiste)
            if cle not in vus:
                vus[cle] = c
                rendu["ajouter"].append(c)
            elif vus[cle].source != SOURCE_TOPIC:
                rendu["confirmer"].append((vus[cle], c))
    return rendu


def _montre(description: str, nom: str) -> bool:
    """La description a une ligne « … : nom » (l'introducteur « Master by » du
    distributeur compris)."""
    return any(
        ":" in ligne and ligne.strip().casefold().endswith(nom.strip().casefold())
        for ligne in description.splitlines()
    )


def descriptions_du_brut(video_ids: set[str]) -> dict[str, str]:
    """`{video_id: description Topic}`, la dernière lecture de chacune."""
    from src.api.ytmusic_brut import SOURCE_DATA
    from src.persistence import brut
    from src.utils.credits_description import est_description_topic

    trouvees = {}
    for _requete, corps, _premiere, _derniere in brut.parcourir(SOURCE_DATA):
        if b"rovided to YouTube" not in corps and b"- Topic" not in corps:
            continue
        try:
            reponse = json.loads(corps)
        except ValueError:
            continue
        for item in reponse.get("items") or []:
            infos = item.get("snippet") or {}
            texte = infos.get("description")
            if item.get("id") not in video_ids or not texte:
                continue
            if est_description_topic(texte, infos.get("channelTitle")):
                trouvees[item["id"]] = texte
    return trouvees


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    parser.add_argument("--exemples", type=int, default=15, help="fiches montrées en détail")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.utils.logger import configurer_journaux
    from src.utils.youtube_utils import extract_video_id, video_pour_credits

    configurer_journaux()
    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")

    fiches = [
        (a.name, t)
        for a in dm.artistes_de_la_base()
        for t in dm.get_artist_tracks(a.id)
        if any(sans_libelle(c) for c in t.credits)
    ]
    videos = {}
    for _nom, t in fiches:
        ids = [video_pour_credits(t)[0], extract_video_id(t.youtube_url)]
        ids += [v.video_id for v in t.videos or []]
        videos[t.id] = [v for v in dict.fromkeys(ids) if v]
    textes = descriptions_du_brut({v for ids in videos.values() for v in ids})

    plans, comptes, roles = {}, collections.Counter(), collections.Counter()
    for nom, t in fiches:
        p = plan(t.credits, [textes[v] for v in videos[t.id] if v in textes], nom)
        plans[t.id] = p
        comptes.update({k: len(v) for k, v in p.items()})
        roles.update(c.role.value if not c.role_detail else c.role_detail for c in p["ajouter"])
        if len(plans) <= args.exemples:
            print(f"  #{t.id} {nom} — {t.title}")
            for c in p["ajouter"]:
                print(f"      + {c.name} : {c.role.value} {c.role_detail or ''}")
            for present, c in p["confirmer"]:
                print(f"      ✓ {c.name} : {c.role.value} (déjà par {present.source})")
            partis = set(p["retirer"]) - {c.name for c in p["ajouter"]}
            partis -= {c.name for _, c in p["confirmer"]}
            if partis:
                print(f"      − {', '.join(sorted(partis))}")
    print(f"{len(fiches)} fiche(s) : {dict(comptes)}")
    print("Rôles ajoutés :", ", ".join(f"{r} {n}" for r, n in roles.most_common(40)))
    for nom, t in fiches:
        if plans[t.id]["laisses"]:
            print(f"  (laissé) #{t.id} {nom} — {t.title} : {', '.join(plans[t.id]['laisses'])}")
    if not args.apply:
        print("(à blanc — relancer avec --apply pour écrire)")
        return 0
    if not _sauvegarder(dm, args):
        return 1
    return _appliquer(dm, plans)


def _appliquer(dm, plans: dict[int, dict]) -> int:
    from src.models import CreditRole

    retires = ajoutes = 0
    confirmations: dict[int, set[str]] = {}
    for tid, p in plans.items():
        if not p["retirer"]:
            continue
        r, a = dm.remplacer_credits_youtube(
            tid,
            [(nom, CreditRole.OTHER.value, SOURCE_TOPIC) for nom in p["retirer"]],
            [(c.name, c.role.value, SOURCE_TOPIC, c.role_detail) for c in p["ajouter"]],
        )
        retires, ajoutes = retires + r, ajoutes + a
        for present, _c in p["confirmer"]:
            for cid in dm.ids_de_credit(tid, present.name, present.role.value, present.role_detail):
                confirmations.setdefault(cid, set()).add(SOURCE_TOPIC)
    confirmes = dm.ajouter_confirmations_credits(confirmations)
    print(f"✅ {retires} retiré(s), {ajoutes} ajouté(s), {confirmes} confirmé(s)")
    return 0


def _sauvegarder(dm, args) -> bool:
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager

    sauvegarde = (
        DatabaseBackupManager(
            db_path=str(dm.db_path), backup_dir=str(Path(dm.db_path).parent / "backups")
        )
        if args.base
        else get_backup_manager()
    )
    backup = sauvegarde.create_backup("before_reprendre_credits_topic")
    if not backup:
        print("❌ Backup impossible — abandon.")
        return False
    print(f"💾 Backup : {backup}")
    return True


if __name__ == "__main__":
    sys.exit(main())
