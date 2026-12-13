"""Albums et titres en latin seul (demandé le 13/12 : les écritures d'origine ne s'affichent pas sur tous les appareils).

« Sunmi/Noir (누아르)/Sunmi - Noir (누아르) - 01 - Noir (누아르).mp3 » → « Sunmi/Noir/Sunmi - Noir - 01 - Noir.mp3 », avec les
étiquettes album et titre, et les <title>/<album> des .nfo (clips, album.nfo). Seule une fin « (écriture d'origine) » derrière un
nom latin est retirée (fusion.nom_latin) : un titre seulement en coréen ou en japonais reste tel quel.

Racines : Musique, Musique-arrivee, Video clip. Jamais de remplacement : un fichier qui existerait déjà sous le nouveau nom reste
en place (conflit). Tout est noté dans data/fusions/journal.jsonl sous un même identifiant : annulable depuis la page Fusion."""
import json
import re
import shutil
import time
from pathlib import Path
from xml.sax.saxutils import escape, unescape

from mutagen import File as MFile
from mutagen.id3 import ID3
from mutagen.mp4 import MP4

from src import fusion

AUDIO = {".m4a", ".mp3", ".flac", ".opus", ".ogg"}
_SUFFIXE = re.compile(r"(-poster|-thumb|-fanart|-landscape|-\d+-\d+)$", re.I)


def nom_fichier(nom: str) -> str:
    """Chaque morceau « A - B - NN - Titre » passe en latin ; les suffixes (-poster, -320-10…) et l'extension sont gardés."""
    p = Path(nom)
    stem, ext = (p.stem, p.suffix) if p.suffix and len(p.suffix) <= 6 else (nom, "")
    m = _SUFFIXE.search(stem)
    suffixe = m.group(1) if m else ""
    if suffixe:
        stem = stem[: -len(suffixe)]
    morceaux = stem.split(" - ")
    neuf = " - ".join(fusion.propre(fusion.nom_latin(x)) if fusion.nom_latin(x) != x else x for x in morceaux)
    return neuf + suffixe + ext


def lire_titres(chemin: Path) -> dict:
    f = MFile(chemin)
    if f is None or f.tags is None:
        return {}
    t = f.tags
    if isinstance(f, MP4):
        return {k: [str(v) for v in t[k]] for k in ("\xa9alb", "\xa9nam") if k in t}
    if isinstance(t, ID3):
        return {k: [str(v) for v in t[k].text] for k in ("TALB", "TIT2") if k in t}
    return {k: [str(v) for v in t[k]] for k in ("album", "title") if k in t}


def titres_latins(valeurs: dict) -> dict:
    sortie = {}
    for k, v in valeurs.items():
        n = [fusion.nom_latin(x) for x in v]
        if n != v:
            sortie[k] = n
    return sortie


def nfo_latin(texte: str) -> str:
    return re.sub(r"(<(title|album)>)(.*?)(</\2>)", lambda m: m.group(1) + escape(fusion.nom_latin(unescape(m.group(3)))) + m.group(4),
                  texte)


def plan(racines=None) -> list[dict]:
    """[{de, vers, etiquettes, nfo}] pour chaque fichier d'album (racine/artiste/album/…) à renommer ou réétiqueter."""
    actions = []
    for racine in (racines or fusion.RACINES):
        if not racine.is_dir():
            continue
        for artiste in sorted(x for x in racine.iterdir() if x.is_dir() and not x.name.startswith("@")):
            for album in sorted(x for x in artiste.iterdir() if x.is_dir() and not x.name.startswith("@") and x.name != "extrafanart"):
                album_neuf = fusion.propre(fusion.nom_latin(album.name)) if fusion.nom_latin(album.name) != album.name else album.name
                for f in sorted(album.rglob("*")):
                    if not f.is_file() or "@eaDir" in f.parts or f.name == "Thumbs.db":
                        continue
                    rel = f.relative_to(album)
                    vers = artiste / album_neuf / Path(*[nom_fichier(p) for p in rel.parts])
                    a = {"de": str(f), "vers": str(vers)}
                    if f.suffix.lower() in AUDIO:
                        try:
                            et = titres_latins(lire_titres(f))
                        except Exception:
                            et = {}
                        if et:
                            a["etiquettes"] = et
                    elif f.suffix.lower() == ".nfo":
                        try:
                            texte = f.read_text(encoding="utf-8", errors="replace")
                        except OSError:
                            texte = ""
                        if nfo_latin(texte) != texte:
                            a["nfo"] = True
                    if a["de"] != a["vers"] or "etiquettes" in a or "nfo" in a:
                        actions.append(a)
    return actions


def appliquer(emby, essai: bool = False, journal=print) -> dict:
    actions = plan()
    bilan = {"fichiers": len(actions), "deplaces": 0, "etiquettes": 0, "nfo": 0, "conflits": [], "albums": set()}
    if essai:
        bilan["albums"] = sorted({str(Path(a["de"]).parent) for a in actions if a["de"] != a["vers"]})
        bilan["exemples"] = actions[:15]
        return bilan
    d = fusion._DOSSIER["d"]
    d.mkdir(parents=True, exist_ok=True)
    fid = "latin-albums-" + time.strftime("%Y%m%d-%H%M%S")
    vieux_dossiers = set()
    with open(d / "journal.jsonl", "a", encoding="utf-8") as j:
        for a in actions:
            de, vers = Path(a["de"]), Path(a["vers"])
            try:
                if a.get("etiquettes"):
                    avant = lire_titres(de)
                    j.write(json.dumps({"fusion": fid, "fichier": str(de), "avant": {k: avant[k] for k in a["etiquettes"]}}, ensure_ascii=False) + "\n")
                    j.flush()
                    fusion.ecrire_noms(de, a["etiquettes"])
                    bilan["etiquettes"] += 1
                if a.get("nfo"):
                    texte = de.read_text(encoding="utf-8", errors="replace")
                    j.write(json.dumps({"fusion": fid, "fichier": str(de), "nfo_avant": texte}, ensure_ascii=False) + "\n")
                    j.flush()
                    de.write_text(nfo_latin(texte), encoding="utf-8")
                    bilan["nfo"] += 1
                if de != vers:
                    if vers.exists():
                        bilan["conflits"].append(str(de))
                        continue
                    vers.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(de), str(vers))
                    j.write(json.dumps({"fusion": fid, "deplace": {"de": str(de), "vers": str(vers)}}, ensure_ascii=False) + "\n")
                    j.flush()
                    bilan["deplaces"] += 1
                    vieux_dossiers.add(de.parent)
                    bilan["albums"].add(str(vers.parent))
            except Exception as ex:                           # un fichier en échec n'arrête pas les autres
                bilan["conflits"].append(f"{de.name} : {ex}"[:200])
    for v in sorted(vieux_dossiers, key=lambda p: -len(p.parts)):   # dossiers d'album vidés
        for x in (v, v.parent):
            if x.exists() and x.parent.parent.parent.exists():
                for reste in ("@eaDir", "Thumbs.db"):
                    r = x / reste
                    if r.is_dir():
                        shutil.rmtree(r, ignore_errors=True)
                    elif r.exists():
                        r.unlink()
                try:
                    x.rmdir()
                except OSError:
                    pass
    bilan["albums"] = len(bilan["albums"])
    fusion._historique(d, {"fusion": fid, "nouveau": "albums et titres en latin seul", "anciens": [], "fichiers": bilan["etiquettes"] + bilan["nfo"],
                           "dossiers": bilan["albums"], "quand": int(time.time())})
    fusion.deux_analyses(emby)
    return bilan
