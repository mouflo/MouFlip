"""Range le dossier d'arrivée des morceaux (Downtify) comme la Musique déjà propre.

Pour chaque morceau terminé :
- retrouve son enregistrement sur MusicBrainz par l'ISRC écrit dans le fichier ;
- choisit l'album : si le morceau existe sur un album ou un EP de l'artiste, c'est
  cet album (le plus ancien) ; sinon le single ; jamais une compilation, un live, un remix ;
- range en « Artiste/Album/Artiste - Album - NN - Titre.ext » (même dossier d'artiste
  que dans la Musique si l'artiste y est déjà), avec le .lrc et la pochette folder.jpg ;
- réécrit album, numéro de piste, date et identifiants MusicBrainz dans le fichier.

Ne touche JAMAIS à la Musique (lue seulement), ne remplace jamais un fichier.
Un morceau sans ISRC ou inconnu de MusicBrainz est laissé tel quel (noté dans le rapport).

Lancement : venv/bin/python outils/ranger_arrivee.py [--essai]   (--essai : rien n'est déplacé)
"""
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from mutagen import File as MFile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.config import load_secrets_env  # noqa: E402
load_secrets_env()                       # clé fanart.tv
from src import fusion, images_artistes  # noqa: E402
from mutagen.id3 import ID3, TALB, TPE2, TRCK, TPOS, TDRC, TXXX, APIC
from mutagen.mp4 import MP4, MP4FreeForm, MP4Cover

ARRIVEE = Path(os.environ.get("ARRIVEE", "/mnt/mouflosyno/Emby-Media/Musique-arrivee"))
MUSIQUE = Path(os.environ.get("MUSIQUE", "/mnt/mouflosyno/Emby-Media/Musique"))
DONNEES = Path(__file__).resolve().parent.parent / "data" / "arrivee"
UA = "MouFlip/0.1 (appli personnelle de rangement de clips)"
AUDIO = {".m4a", ".mp3", ".flac", ".opus", ".ogg"}
CALME = 600          # un fichier modifié il y a moins de 10 min est peut-être en cours
TYPES_ALBUM = ("Album", "EP")

_dernier = [0.0]


def _mb(url, params):
    """Appel MusicBrainz : 1 requête par seconde au plus, réessais si surchargé."""
    for essai in range(5):
        attente = 1.1 - (time.time() - _dernier[0])
        if attente > 0:
            time.sleep(attente)
        _dernier[0] = time.time()
        try:
            r = requests.get(url, params=params, headers={"User-Agent": UA, "Accept": "application/json"}, timeout=30)
        except requests.RequestException:
            time.sleep(3 * (essai + 1))
            continue
        if r.status_code == 200:
            return r.json()
        if r.status_code in (429, 503):
            time.sleep(3 * 2 ** essai)
            continue
        return None
    raise RuntimeError("MusicBrainz ne répond pas")


def propre(nom: str) -> str:
    """Nom de dossier/fichier comme dans la Musique (caractères interdits → _)."""
    nom = re.sub(r'[\\/:*?"<>|]', "_", nom).strip()
    return nom.rstrip(". ") or "_"


# ---------- étiquettes ----------

def _mp4_txt(t, cle):
    v = t.get("----:com.apple.iTunes:" + cle)
    return bytes(v[0]).decode("utf-8", "ignore") if v else ""


def lire(chemin: Path) -> dict:
    f = MFile(chemin)
    if f is None:
        return {}
    t = f.tags or {}
    if isinstance(f, MP4):
        return {
            "titre": (t.get("\xa9nam") or [""])[0],
            "artiste": (t.get("\xa9ART") or [""])[0],
            "album": (t.get("\xa9alb") or [""])[0],
            "isrc": _mp4_txt(t, "ISRC"),
            "mb_album": _mp4_txt(t, "MusicBrainz Album Id"),
        }
    if isinstance(t, ID3):
        g = lambda k: str(t[k].text[0]) if k in t and t[k].text else ""
        return {"titre": g("TIT2"), "artiste": g("TPE1"), "album": g("TALB"), "isrc": g("TSRC"),
                "mb_album": g("TXXX:MusicBrainz Album Id")}
    e = MFile(chemin, easy=True) or {}
    g = lambda k: (e.get(k) or [""])[0]
    return {"titre": g("title"), "artiste": g("artist"), "album": g("album"), "isrc": g("isrc"),
            "mb_album": g("musicbrainz_albumid")}


def ecrire(chemin: Path, c: dict, artiste: str, pochette: bytes | None):
    f = MFile(chemin)
    piste = f"{c['piste']}/{c['total']}" if c.get("total") else str(c["piste"])
    ids = {"MusicBrainz Album Id": c["release"], "MusicBrainz Release Group Id": c["rg"],
           "MusicBrainz Album Type": c["type"].lower(), "MusicBrainz Track Id": c["recording"]}
    if c.get("artiste_id"):
        ids["MusicBrainz Artist Id"] = ids["MusicBrainz Album Artist Id"] = c["artiste_id"]
    if isinstance(f, MP4):
        t = f.tags
        t["\xa9alb"] = [c["album"]]
        t["aART"] = [artiste]
        t["trkn"] = [(int(c["piste"]), int(c.get("total") or 0))]
        t["disk"] = [(int(c.get("disque") or 1), int(c.get("disques") or 1))]
        if c.get("date"):
            t["\xa9day"] = [c["date"]]
        for k, v in ids.items():
            t["----:com.apple.iTunes:" + k] = [MP4FreeForm(v.encode())]
        if pochette:
            t["covr"] = [MP4Cover(pochette, imageformat=MP4Cover.FORMAT_JPEG)]
    elif isinstance(f.tags, ID3):
        t = f.tags
        t.setall("TALB", [TALB(encoding=3, text=c["album"])])
        t.setall("TPE2", [TPE2(encoding=3, text=artiste)])
        t.setall("TRCK", [TRCK(encoding=3, text=piste)])
        t.setall("TPOS", [TPOS(encoding=3, text=f"{c.get('disque') or 1}/{c.get('disques') or 1}")])
        if c.get("date"):
            t.setall("TDRC", [TDRC(encoding=3, text=c["date"])])
        for k, v in ids.items():
            t.setall("TXXX:" + k, [TXXX(encoding=3, desc=k, text=v)])
        if pochette:
            t.setall("APIC", [APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=pochette)])
    else:
        e = MFile(chemin, easy=True)
        e["album"] = c["album"]
        e["albumartist"] = artiste
        e["tracknumber"] = piste
        if c.get("date"):
            e["date"] = c["date"]
        e.save()
        return
    f.save()


# ---------- choix de l'album ----------

def candidats(isrc: str) -> list[dict]:
    """Toutes les sorties officielles qui contiennent cet enregistrement."""
    d = _mb("https://musicbrainz.org/ws/2/recording", {"query": f"isrc:{isrc}", "fmt": "json", "limit": 10})
    out = []
    for rec in (d or {}).get("recordings", []):
        if isrc.upper() not in [i.upper() for i in rec.get("isrcs", [isrc])]:
            continue
        credit = rec.get("artist-credit") or [{}]
        aid = (credit[0].get("artist") or {}).get("id", "")
        for rel in rec.get("releases", []):
            g = rel.get("release-group") or {}
            media = (rel.get("media") or [{}])[0]
            tr = (media.get("track") or [{}])[0]
            credit_rel = rel.get("artist-credit") or []
            if any((x.get("artist") or {}).get("id") == "89ad4ac3-39f7-470e-963a-56509c546377" for x in credit_rel):
                continue                                    # « Various Artists » : une compilation
            out.append({
                "recording": rec["id"], "artiste_id": aid, "rg_titre": g.get("title", ""),
                "release": rel["id"], "album": rel.get("title", ""), "date": rel.get("date", ""),
                "statut": rel.get("status", ""), "pays": rel.get("country", ""),
                "rg": g.get("id", ""), "type": g.get("primary-type") or "",
                "secondaires": g.get("secondary-types") or [],
                "piste": tr.get("number", ""), "total": media.get("track-count") or rel.get("track-count") or 0,
                "disque": media.get("position", 1),
            })
    return out


def choisir(cands: list[dict]) -> dict | None:
    """Album ou EP le plus ancien s'il existe, sinon le single ; jamais compilation/live/remix."""
    ok = [c for c in cands if c["statut"] == "Official" and not c["secondaires"]
          and c["type"] in TYPES_ALBUM + ("Single",) and str(c["piste"]).isdigit()]
    if not ok:
        return None
    albums = [c for c in ok if c["type"] in TYPES_ALBUM]
    pool = albums or ok
    # groupe de sorties le plus ancien
    premiere = {}
    for c in pool:
        d = c["date"] or "9999"
        premiere[c["rg"]] = min(premiere.get(c["rg"], "9999"), d)
    rg = min(premiere, key=lambda k: (premiere[k], k))
    sorties = [c for c in pool if c["rg"] == rg]
    # sortie mondiale numérique d'abord, puis la plus fréquente par nombre de pistes
    nb = {}
    for c in sorties:
        nb[c["total"]] = nb.get(c["total"], 0) + 1
    # la sortie qui porte le nom du groupe de sorties (pas une réédition « Moonlight Edition »), mondiale numérique d'abord,
    # puis la plus fréquente par nombre de pistes
    sorties.sort(key=lambda c: (c["album"] != c["rg_titre"], c["pays"] != "XW", -nb[c["total"]], c["date"] or "9999", c["release"]))
    c = dict(sorties[0])
    if c.get("rg_titre"):
        c["album"] = c["rg_titre"]
    c["date"] = premiere[rg] if premiere[rg] != "9999" else c["date"]
    return c


# ---------- noms dans le style de la Musique : « Nom latin (nom d'origine) » ----------

_NON_LATIN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u1100-\u11ff\u0400-\u04ff\u0e00-\u0e7f]")


def est_latin(s: str) -> bool:
    return not _NON_LATIN.search(s or "")


def nom_album(c: dict) -> str:
    """Titre de l'album en lettres latines seules (demandé le 13/12) : le titre latin d'une autre sortie s'il existe."""
    t = fusion.nom_latin(c["album"])
    if est_latin(t):
        return t
    d = _mb(f"https://musicbrainz.org/ws/2/release-group/{c['rg']}", {"inc": "releases", "fmt": "json"}) or {}
    for r in d.get("releases", []):
        if est_latin(r.get("title", "")) and r.get("title"):
            return fusion.nom_latin(r["title"])
    return t


def nom_artiste(aid: str, nom_tag: str) -> str:
    """Nom d'un artiste qui n'est pas encore dans la Musique : le nom latin seul (« PSY », pas « PSY (싸이) »)."""
    if not aid:
        return nom_tag
    d = _mb(f"https://musicbrainz.org/ws/2/artist/{aid}", {"inc": "aliases", "fmt": "json"}) or {}
    nom = d.get("name") or nom_tag
    if est_latin(nom):
        return nom
    latin = ""
    for a in sorted(d.get("aliases", []), key=lambda a: (not a.get("primary"), a.get("locale") != "en")):
        if est_latin(a.get("name", "")) and (a.get("locale") or "").split("_")[0] in ("en", "ja", "ko", "zh") or a.get("locale") in ("ja_Latn", "ko_Latn"):
            latin = a["name"]
            break
    if not latin:
        tri = d.get("sort-name", "")
        if est_latin(tri) and tri:
            latin = " ".join(reversed([x.strip() for x in tri.split(",", 1)])) if "," in tri else tri
    return latin or nom          # nom latin seul (demandé le 13/12 : les écritures d'origine ne s'affichent pas partout)


# ---------- dossiers d'artistes de la Musique ----------

def carte_artistes() -> dict:
    """Identifiant MusicBrainz d'artiste (et nom en minuscules) → nom du dossier dans la Musique."""
    fic = DONNEES / "artistes_musique.json"
    if fic.exists() and time.time() - fic.stat().st_mtime < 86400:
        carte = json.loads(fic.read_text())
        if carte.get("_v") == 2:
            return carte
    carte = {"_v": 2}
    if MUSIQUE.is_dir():
        for d in sorted(MUSIQUE.iterdir()):
            if not d.is_dir() or d.name.startswith("@"):
                continue
            carte.setdefault("nom:" + d.name.lower(), d.name)
            if " (" in d.name:
                carte.setdefault("nom:" + d.name.split(" (")[0].lower(), d.name)
            for f in d.rglob("*"):
                if "@eaDir" in f.parts or f.suffix.lower() not in AUDIO:
                    continue
                try:
                    m = MFile(f, easy=True) or {}
                    aid = (m.get("musicbrainz_albumartistid") or m.get("musicbrainz_artistid") or [""])[0]
                    nom = (m.get("albumartist") or m.get("artist") or [""])[0]
                except Exception:
                    aid, nom = "", ""
                if nom:
                    carte.setdefault("aa:" + d.name, nom)     # le nom d'artiste écrit dans SES fichiers (pas forcément le nom du dossier)
                if aid:
                    carte.setdefault("id:" + aid, d.name)
                if nom:
                    carte.setdefault("nom:" + nom.lower(), d.name)
                break
    DONNEES.mkdir(parents=True, exist_ok=True)
    fic.write_text(json.dumps(carte, ensure_ascii=False, indent=1))
    return carte


def dossier_artiste(carte, aid, nom_tag, dossier_actuel) -> str:
    """Le dossier de la Musique si l'artiste y est déjà (nom gardé tel quel), sinon un nom de style."""
    existant = (carte.get("id:" + aid) or carte.get("nom:" + (nom_tag or "").lower())
                or carte.get("nom:" + dossier_actuel.lower()))
    if existant:
        return existant
    cle = "nouveau:" + (aid or dossier_actuel)
    if cle not in carte:
        carte[cle] = propre(nom_artiste(aid, nom_tag or dossier_actuel)) if aid else dossier_actuel
    return carte[cle]


def pochette_rg(rg: str) -> bytes | None:
    try:
        r = requests.get(f"https://coverartarchive.org/release-group/{rg}/front-1200",
                         headers={"User-Agent": UA}, timeout=30)
        if r.status_code == 200 and r.content[:3] == b"\xff\xd8\xff":
            return r.content
    except requests.RequestException:
        pass
    return None


def une_seule_pochette(album: Path) -> str:
    """Downtify écrit cover.jpg, le rangement folder.jpg : c'est la même pochette en double. On garde la plus grande (en pixels)
    sous le nom folder.jpg (son style) ; l'autre va dans data/sauvegardes/pochettes/. Renvoie ce qui a été fait."""
    from PIL import Image
    cover, folder = album / "cover.jpg", album / "folder.jpg"
    if not cover.exists():
        return ""
    if not folder.exists():
        shutil.move(str(cover), str(folder))
        return "cover.jpg → folder.jpg"
    def pixels(f):
        try:
            with Image.open(f) as im:
                return im.size[0] * im.size[1]
        except Exception:
            return 0
    sauve = DONNEES.parent / "sauvegardes" / "pochettes" / datetime.now().strftime("%Y-%m-%d") / album.parent.name / album.name
    sauve.mkdir(parents=True, exist_ok=True)
    if pixels(cover) > pixels(folder):
        shutil.move(str(folder), str(sauve / "folder.jpg"))
        shutil.move(str(cover), str(folder))
        return "cover.jpg plus grande gardée en folder.jpg"
    shutil.move(str(cover), str(sauve / "cover.jpg"))
    return "cover.jpg en double retirée"


# ---------- passage ----------

def latin_cles_titre(chemin: Path) -> list:
    f = MFile(chemin)
    return ["\xa9nam"] if isinstance(f, MP4) else (["TIT2"] if isinstance(f.tags, ID3) else ["title"])


def traiter(chemin: Path, carte: dict, essai: bool) -> dict:
    tags = lire(chemin)
    if tags.get("mb_album"):
        return {"etat": "deja_range"}
    if not tags.get("isrc"):
        return {"etat": "sans_isrc"}
    c = choisir(candidats(tags["isrc"]))
    if not c:
        return {"etat": "inconnu_musicbrainz", "isrc": tags["isrc"]}
    rel = chemin.relative_to(ARRIVEE)
    art = dossier_artiste(carte, c["artiste_id"], tags.get("artiste"), rel.parts[0])
    c["album"] = nom_album(c)
    album = propre(c["album"])
    titre_latin = fusion.nom_latin(tags.get("titre") or chemin.stem.split(" - ")[-1])     # « Gashina (가시나) » → « Gashina »
    titre = propre(titre_latin)
    nom = f"{art} - {album} - {int(c['piste']):02d} - {titre}{chemin.suffix.lower()}"
    dest = ARRIVEE / art / album / nom
    res = {"etat": "range", "de": str(rel), "vers": str(dest.relative_to(ARRIVEE)),
           "album": c["album"], "type": c["type"], "change": dest != chemin}
    if essai:
        return res
    if dest != chemin and dest.exists():
        return {**res, "etat": "doublon"}
    dest.parent.mkdir(parents=True, exist_ok=True)
    folder = dest.parent / "folder.jpg"
    pochette = None
    if not folder.exists() and not (dest.parent / "folder.png").exists():
        pochette = pochette_rg(c["rg"])
        if pochette:
            folder.write_bytes(pochette)
    elif folder.exists():
        pochette = folder.read_bytes()
    if tags.get("titre") and titre_latin != tags["titre"]:
        fusion.ecrire_noms(chemin, {k: [titre_latin] for k in latin_cles_titre(chemin)})
    ecrire(chemin, c, carte.get("aa:" + art) or art, pochette)   # même artiste de l'album que ses fichiers : pas de doublon dans Emby
    fusion.appliquer_alias(chemin)                                  # noms fusionnés dans MouFlip : le nom choisi
    if dest != chemin:
        shutil.move(str(chemin), str(dest))
        lrc = chemin.with_suffix(".lrc")
        if lrc.exists() and not dest.with_suffix(".lrc").exists():
            shutil.move(str(lrc), str(dest.with_suffix(".lrc")))
        ancien = chemin.parent
        reste_audio = any(f.suffix.lower() in AUDIO for f in ancien.iterdir())
        if not reste_audio:
            cover = ancien / "cover.jpg"
            if cover.exists() and not folder.exists() and not (dest.parent / "folder.png").exists():
                shutil.move(str(cover), str(folder))
            for f in list(ancien.iterdir()):
                if f.name in ("cover.jpg", "folder.jpg", "Thumbs.db"):
                    f.unlink()
            if not any(ancien.iterdir()):
                ancien.rmdir()
                if not any(ancien.parent.iterdir()):
                    ancien.parent.rmdir()
    else:
        cover = dest.parent / "cover.jpg"
        if cover.exists() and not folder.exists():
            shutil.move(str(cover), str(folder))
    return res


def main():
    essai = "--essai" in sys.argv
    DONNEES.mkdir(parents=True, exist_ok=True)
    verrou = DONNEES / "verrou"
    if verrou.exists() and time.time() - verrou.stat().st_mtime < 6 * 3600:
        return
    verrou.write_text(str(os.getpid()))
    try:
        if not ARRIVEE.is_dir():
            print("Dossier d'arrivée absent (NAS pas monté ?)")
            return
        fic_etat = DONNEES / "etat.json"
        etat = json.loads(fic_etat.read_text()) if fic_etat.exists() else {}
        carte = carte_artistes()
        maintenant = time.time()
        fichiers = sorted(f for f in ARRIVEE.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO
                          and "@eaDir" not in f.parts and maintenant - f.stat().st_mtime > CALME)
        bilan = {}
        for f in fichiers:
            cle = str(f.relative_to(ARRIVEE))
            vu = etat.get(cle)
            if vu and vu.get("mtime") == int(f.stat().st_mtime) and vu["etat"] != "erreur":
                continue
            try:
                r = traiter(f, carte, essai)
            except Exception as e:  # un fichier en échec n'arrête pas les autres
                r = {"etat": "erreur", "erreur": f"{e.__class__.__name__}: {e}"[:200]}
                print("   ", r["erreur"], flush=True)
            bilan[r["etat"]] = bilan.get(r["etat"], 0) + 1
            if r.get("change") or r["etat"] not in ("deja_range", "range"):
                print(f"{r['etat']:20} {cle}" + (f"  →  {r['vers']}" if r.get("change") else ""), flush=True)
            if essai:
                continue
            final = ARRIVEE / r["vers"] if r["etat"] == "range" else f
            if r["etat"] == "range":
                etat.pop(cle, None)
            if final.exists():
                etat[str(final.relative_to(ARRIVEE))] = {**r, "mtime": int(final.stat().st_mtime),
                                                          "quand": datetime.now().isoformat(timespec="seconds")}
            fic_etat.write_text(json.dumps(etat, ensure_ascii=False, indent=1))
        if bilan:
            print(datetime.now().strftime("%d/%m %H:%M"), "bilan :", bilan, flush=True)
        if not essai:                                  # une seule pochette par album (cover.jpg de Downtify + folder.jpg)
            n = 0
            for cover in ARRIVEE.glob("*/*/cover.jpg"):
                if "@eaDir" not in cover.parts and time.time() - cover.stat().st_mtime > CALME and une_seule_pochette(cover.parent):
                    n += 1
            if n:
                print(datetime.now().strftime("%d/%m %H:%M"), f"pochettes en double réglées : {n}", flush=True)
        if not essai:                                  # images des nouveaux artistes (portrait, fonds, logo, bannière, biographie)
            try:
                b_img = images_artistes.passage(ARRIVEE, MUSIQUE, DONNEES, journal=lambda t: print(t, flush=True))
                if b_img:
                    print(datetime.now().strftime("%d/%m %H:%M"), "images :", b_img, flush=True)
            except Exception as e:
                print("images des artistes :", e, flush=True)
    finally:
        verrou.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
