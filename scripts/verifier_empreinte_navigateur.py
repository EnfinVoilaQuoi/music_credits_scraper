"""Le navigateur sans fenêtre annonce-t-il la même chose qu'en fenêtre ?

Pour patchright puis Playwright : lance le Chromium SANS fenêtre avec nos options
(`empreinte_navigateur.options_de_lancement`), puis EN FENÊTRE (hors de l'écran,
la référence), et compare ce que voit un serveur LOCAL (aucun site externe) :
User-Agent et `sec-ch-ua` reçus, `navigator.userAgent`, marques, valeurs
détaillées (`getHighEntropyValues`), dans la page ET dans une iframe d'un autre
site (processus à part, comme le défi Cloudflare). Seul écart toléré :
`platformVersion` (Playwright le tire de l'UA imposé, « 10.0 »), cohérent entre
page et iframe.

À relancer après toute mise à jour de patchright, de Playwright ou de leurs
navigateurs (`/bilan` du début de mois, avec `scripts/paquets_en_retard.py`).

Usage : python scripts/verifier_empreinte_navigateur.py [--bibliotheque patchright|playwright]
Code de sortie : 0 cohérent · 1 écart · 2 navigateur absent.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if "pytest" not in sys.modules:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from src.scrapers.empreinte_navigateur import options_de_lancement  # noqa: E402

#: Écart attendu, et pourquoi (voir le docstring).
TOLERES = {"he.platformVersion"}

_HE = """async () => ({
  ua: navigator.userAgent,
  appVersion: navigator.appVersion,
  webdriver: navigator.webdriver,
  brands: navigator.userAgentData.brands,
  he: await navigator.userAgentData.getHighEntropyValues(
    ['architecture', 'bitness', 'model', 'platformVersion', 'fullVersionList', 'wow64'])
})"""


class _Echo(BaseHTTPRequestHandler):
    recus: dict = {}
    port = 0

    def do_GET(self):  # noqa: N802 — nom imposé par http.server
        _Echo.recus[self.headers.get("Host", "").split(":")[0] + self.path] = {
            k.lower(): v for k, v in self.headers.items()
        }
        if self.path == "/page":
            corps = f'<iframe src="http://localhost:{_Echo.port}/cadre"></iframe>'
        else:
            corps = "cadre"
        corps = corps.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Accept-CH", "Sec-CH-UA-Full-Version-List")
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)

    def log_message(self, *args):
        pass


def _aplatir(prefixe: str, valeur, sortie: dict) -> dict:
    if isinstance(valeur, dict):
        for k, v in valeur.items():
            _aplatir(f"{prefixe}.{k}" if prefixe else k, v, sortie)
    else:
        sortie[prefixe] = json.dumps(valeur, ensure_ascii=False)
    return sortie


async def _empreinte(bibliotheque: str, headless: bool) -> dict:
    api = importlib.import_module(f"{bibliotheque}.async_api")
    kwargs = options_de_lancement(headless, bibliotheque=bibliotheque)
    if not headless:
        kwargs["args"] = ["--window-position=-32000,-32000"]
    _Echo.recus.clear()
    with tempfile.TemporaryDirectory() as profil:
        async with api.async_playwright() as pw:
            ctx = await pw.chromium.launch_persistent_context(profil, headless=headless, **kwargs)
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await page.goto(f"http://127.0.0.1:{_Echo.port}/page")
                await page.reload()  # les client hints détaillés demandés par Accept-CH
                await page.wait_for_timeout(500)
                vu = {"page": await page.evaluate(_HE)}
                vu["cadre"] = await page.frames[1].evaluate(_HE)
            finally:
                await ctx.close()
    for nom, cle in (("page", "127.0.0.1/page"), ("cadre", "localhost/cadre")):
        recu = _Echo.recus.get(cle, {})
        vu[nom]["en_tetes"] = {
            k: recu.get(k) for k in ("user-agent", "sec-ch-ua", "sec-ch-ua-full-version-list")
        }
    return {nom: _aplatir("", v, {}) for nom, v in vu.items()}


async def verifier(bibliotheque: str) -> int:
    reference = await _empreinte(bibliotheque, headless=False)
    sans_fenetre = await _empreinte(bibliotheque, headless=True)
    print(f"── {bibliotheque} : {reference['page']['ua']}")
    ecarts = 0
    for nom in ("page", "cadre"):
        for cle, attendu in reference[nom].items():
            obtenu = sans_fenetre[nom].get(cle)
            if obtenu == attendu:
                continue
            tolere = cle in TOLERES
            ecarts += not tolere
            print(
                f"  {'toléré' if tolere else 'ÉCART '} {nom}.{cle} : {obtenu} au lieu de {attendu}"
            )
    # L'écart toléré doit au moins être le même dans la page et l'iframe.
    for cle in TOLERES:
        if sans_fenetre["page"].get(cle) != sans_fenetre["cadre"].get(cle):
            ecarts += 1
            print(f"  ÉCART  {cle} diffère entre la page et l'iframe")
    print(f"  {'cohérent' if not ecarts else f'{ecarts} écart(s)'}")
    return ecarts


async def main(bibliotheques: list[str]) -> int:
    serveur = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    _Echo.port = serveur.server_address[1]
    threading.Thread(target=serveur.serve_forever, daemon=True).start()
    code = 0
    try:
        for b in bibliotheques:
            try:
                if await verifier(b):
                    code = max(code, 1)
            except (ImportError, OSError) as exc:
                print(f"── {b} : navigateur indisponible ({exc})")
                code = 2
    finally:
        serveur.shutdown()
    return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--bibliotheque", choices=("patchright", "playwright"), action="append")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.bibliotheque or ["patchright", "playwright"])))
