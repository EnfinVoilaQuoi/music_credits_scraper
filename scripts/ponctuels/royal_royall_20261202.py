"""Drake « Q&A » #43719 : « Royal » (chaîne Topic) et « Royall » (Genius) sont un
même producteur (décision utilisateur 2026-12-02). Les deux graphies ont une
lettre d'écart, que le juge des graphies ne fond pas d'office.

La ligne YouTube part et se refuse (sinon la phase YouTube la reposerait : sa
clé « royal » n'est pas celle de « Royall ») ; YouTube passe en confirmation
de la ligne Genius.

    python scripts/ponctuels/royal_royall_20261202.py           # à blanc
    python scripts/ponctuels/royal_royall_20261202.py --apply
"""

import sys

from sqlalchemy import text

from src.utils.corrections_fiches import memoriser_credit_refuse
from src.utils.data_manager import DataManager
from src.utils.database_backup import get_backup_manager

FICHE = 43719
ROLE = "Producer"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    dm = DataManager()
    a = dm.get_artist_by_name("Drake")
    fiche = next(t for t in dm.get_artist_tracks(a.id) if t.id == FICHE)
    with dm.engine.connect() as conn:
        lignes = conn.execute(
            text("SELECT id, name, source FROM credits WHERE track_id = :t AND role = :r"),
            {"t": FICHE, "r": ROLE},
        ).fetchall()
    royal = [x for x in lignes if x.name == "Royal" and x.source == "youtube_topic"]
    royall = [x for x in lignes if x.name == "Royall" and x.source == "genius"]
    print(f"#{fiche.id} {fiche.title} : Royal {royal} → Royall {royall}")
    if len(royal) != 1 or len(royall) != 1:
        print("Lignes attendues absentes : rien à faire.")
        return 1
    if "--apply" not in sys.argv:
        print("(à blanc)")
        return 0
    print(get_backup_manager().create_backup("before_royal_royall_20261202"))
    memoriser_credit_refuse(fiche, "Royal", ROLE)
    print("retiré :", dm.forget_credit(FICHE, "Royal", ROLE))
    print("confirmé :", dm.ajouter_confirmations_credits({royall[0].id: {"youtube_topic"}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
