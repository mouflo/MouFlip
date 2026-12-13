"""Images des NOUVEAUX artistes de « Musique-arrivee » (ceux qui n'ont pas encore de dossier dans la Musique), comme dans la Musique :
folder.jpg (portrait), fanart.jpg / fanart1.jpg / fanart2.jpg (fonds), logo.png, banner.jpg, artist.nfo (biographie en français d'abord),
plus la pochette folder.jpg d'un album qui n'en a pas.

Choix automatique : l'image la plus aimée sur fanart.tv, sinon TheAudioDB. Jamais de remplacement automatique d'un fichier existant ;
un remplacement demandé depuis la page sauvegarde d'abord l'ancienne image (data/sauvegardes/arrivee/). La Musique n'est jamais touchée.
Une panne d'une source n'est jamais « rien trouvé » : l'artiste est noté en erreur et repris plus tard."""
import hashlib
import io
import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

import requests
from mutagen import File as MFile
from mutagen.id3 import ID3
from mutagen.mp4 import MP4

from src import images_perso, nfo, sources

UA = sources.UA
AUDIO = {".m4a", ".mp3", ".flac", ".opus", ".ogg"}
# emplacement → (fichier, type de candidats, rang dans la liste des candidats)
EMPLACEMENTS = {"vignette": ("folder.jpg", "vignette", 0), "fanart": ("fanart.jpg", "fanart", 0), "fanart1": ("fanart1.jpg", "fanart", 1),
                "fanart2": ("fanart2.jpg", "fanart", 2), "logo": ("logo.png", "logo", 0), "banniere": ("banner.jpg", "banniere", 0)}
NOMS = {"vignette": "Portrait", "fanart": "Fond 1", "fanart1": "Fond 2", "fanart2": "Fond 3", "logo": "Logo", "banniere": "Bannière"}
REPRISE_PANNE = 86400            # une panne : on réessaie le lendemain
REPRISE_MANQUE = 7 * 86400       # des images manquent : on regarde de nouveau chaque semaine (fanart.tv s'enrichit)


def _tags_bruts(f: Path) -> dict:
    """Identifiants MusicBrainz écrits par le rangement (artiste, groupe de sorties), album et artiste."""
    try:
        m = MFile(f)
    except Exception:
        return {}
    if m is None or m.tags is None:
        return {}
    t = m.tags
    if isinstance(m, MP4):
        g = lambda k: bytes(t["----:com.apple.iTunes:" + k][0]).decode("utf-8", "ignore") if "----:com.apple.iTunes:" + k in t else ""
        return {"artiste_id": g("MusicBrainz Album Artist Id") or g("MusicBrainz Artist Id"), "rg": g("MusicBrainz Release Group Id"),
                "album": (t.get("\xa9alb") or [""])[0], "artiste": (t.get("aART") or t.get("\xa9ART") or [""])[0]}
    if isinstance(t, ID3):
        g = lambda k: str(t[k].text[0]) if k in t and t[k].text else ""
        return {"artiste_id": g("TXXX:MusicBrainz Album Artist Id") or g("TXXX:MusicBrainz Artist Id"), "rg": g("TXXX:MusicBrainz Release Group Id"),
                "album": g("TALB"), "artiste": g("TPE2") or g("TPE1")}
    return {}


def _audios(d: Path):
    return sorted(f for f in d.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO and "@eaDir" not in f.parts)


def mbid_du_dossier(d: Path) -> str:
    """L'identifiant MusicBrainz de l'artiste, lu dans un morceau déjà rangé (le plus fréquent si plusieurs)."""
    vus = {}
    for f in _audios(d)[:12]:
        aid = _tags_bruts(f).get("artiste_id", "").split(";")[0].strip()
        if aid:
            vus[aid] = vus.get(aid, 0) + 1
    return max(vus, key=vus.get) if vus else ""


def present(d: Path) -> dict:
    """{emplacement: nom du fichier présent ou ""} (un portrait en folder.png compte)."""
    sortie = {}
    for emp, (fichier, _t, _r) in EMPLACEMENTS.items():
        variantes = [fichier] + ([Path(fichier).with_suffix(".png").name] if fichier.endswith(".jpg") else []) + (["clearlogo.png"] if emp == "logo" else [])
        sortie[emp] = next((v for v in variantes if (d / v).exists()), "")
    return sortie


def telecharger(url: str, type_: str) -> tuple[bytes, str]:
    r = requests.get(url, headers={"User-Agent": UA}, timeout=40)
    if r.status_code != 200:
        raise sources.SourceIndisponible(f"{url.split('/')[2]} a répondu {r.status_code}")
    return images_perso.preparer(type_, r.content)


def candidats(mbid: str) -> dict:
    """{type: [{url, source}]} + fiche MusicBrainz + biographie. Lève SourceIndisponible si une source est en panne."""
    fanart = sources.images_fanart(mbid)
    audiodb = sources.images_audiodb(mbid)
    fiche = sources.fiche_mb(mbid)
    bio = sources.choisir_biographie(audiodb, sources.biographie_wikipedia(fiche))
    return {"candidats": sources.candidats_images(audiodb, fanart), "fiche": fiche, "bio": bio,
            "genre": audiodb.get("genre") or (fiche.get("genres") or [""])[0], "fanart_cle": fanart.get("cle", False)}


def equiper(d: Path, mbid: str, chemin_final: str) -> dict:
    """Pose les images manquantes d'un artiste (jamais de remplacement). Retourne la fiche à garder."""
    infos = candidats(mbid)
    cands = infos["candidats"]
    deja = present(d)
    poses, erreurs = {}, []
    for emp, (fichier, type_, rang) in EMPLACEMENTS.items():
        if deja[emp]:
            continue
        liste = cands.get(type_) or []
        if len(liste) <= rang:
            continue
        choix = liste[rang]
        try:
            octets, _ext = telecharger(choix["url"], type_)
        except (requests.RequestException, sources.SourceIndisponible, images_perso.ImageError) as e:
            erreurs.append(f"{NOMS[emp]} : {e}")
            continue
        cible = d / fichier
        if not cible.exists():
            cible.write_bytes(octets)
            poses[emp] = choix
    if not (d / "artist.nfo").exists():
        fiche, (texte, _lg, _src) = infos["fiche"], infos["bio"]
        vignette = (cands.get("vignette") or [{}])[0].get("url", "")
        (d / "artist.nfo").write_text(nfo.nfo_artiste(fiche.get("nom") or d.name, mbid, infos["genre"], fiche.get("pays", ""), fiche.get("debut", ""),
                                                      texte, vignette, chemin_final, genre_defaut=""), encoding="utf-8")
    apres = present(d)
    return {"mbid": mbid, "nom": infos["fiche"].get("nom") or d.name, "poses": poses, "candidats": cands,
            "manque": [e for e, v in apres.items() if not v], "bio_source": infos["bio"][2], "bio_langue": infos["bio"][1],
            "erreurs": erreurs, "quand": time.time()}


def pochettes_albums(d: Path, musique: Path) -> list[str]:
    """Pochette folder.jpg des albums de l'artiste qui n'en ont pas (Cover Art Archive, puis iTunes) ; un album déjà dans la Musique est laissé."""
    faits = []
    for album in sorted(x for x in d.iterdir() if x.is_dir() and not x.name.startswith("@")):
        if (album / "folder.jpg").exists() or (album / "folder.png").exists() or (musique / d.name / album.name).exists():
            continue
        morceaux = _audios(album)
        if not morceaux:
            continue
        t = _tags_bruts(morceaux[0])
        try:
            props = sources.couvertures_externes(t.get("rg", ""), t.get("artiste") or d.name, t.get("album") or album.name)
        except sources.SourceIndisponible:
            continue
        for p in props:
            try:
                octets, _ = telecharger(p["url"], "couverture")
            except (requests.RequestException, sources.SourceIndisponible, images_perso.ImageError):
                continue
            if not (album / "folder.jpg").exists():
                (album / "folder.jpg").write_bytes(octets)
                faits.append(album.name)
            break
    return faits


# ---------- passage automatique (appelé par outils/ranger_arrivee.py) ----------

def _lire(fic: Path, defaut):
    try:
        return json.loads(fic.read_text())
    except (OSError, ValueError):
        return defaut


def passage(arrivee: Path, musique: Path, donnees: Path, journal=print) -> dict:
    """Équipe les nouveaux artistes de l'arrivée (fiches gardées dans data/arrivee/artistes.json)."""
    fic = donnees / "artistes.json"
    fiches = _lire(fic, {})
    bilan = {}
    for d in sorted(x for x in arrivee.iterdir() if x.is_dir() and not x.name.startswith("@")):
        if (musique / d.name).exists():
            continue                                         # artiste déjà dans la Musique : il a ses images
        try:
            pochettes = pochettes_albums(d, musique)
        except Exception as e:
            pochettes = []
            journal(f"pochettes {d.name} : {e}")
        if pochettes:
            journal(f"pochette            {d.name} : {', '.join(pochettes)}")
        f = fiches.get(d.name) or {}
        if f.get("erreur"):
            if time.time() - (f.get("essai") or 0) < REPRISE_PANNE:
                continue
        elif f.get("quand") and (not f.get("manque") or time.time() - f["quand"] < REPRISE_MANQUE):
            continue
        mbid = mbid_du_dossier(d)
        if not mbid:
            continue                                         # morceaux pas encore rangés (sans identifiant) : plus tard
        try:
            r = equiper(d, mbid, str(musique / d.name))
        except Exception as e:                               # panne d'une source : jamais « rien trouvé »
            fiches[d.name] = {**f, "mbid": mbid, "erreur": f"{e.__class__.__name__}: {e}"[:200], "essai": time.time()}
            bilan["erreur"] = bilan.get("erreur", 0) + 1
            journal(f"images erreur       {d.name} : {fiches[d.name]['erreur']}")
        else:
            fiches[d.name] = r
            bilan["equipe"] = bilan.get("equipe", 0) + 1
            if r["poses"]:
                journal(f"images              {d.name} : {', '.join(NOMS[e] for e in r['poses'])}"
                        + (f" (manque : {', '.join(NOMS[e] for e in r['manque'])})" if r["manque"] else ""))
        fic.write_text(json.dumps(fiches, ensure_ascii=False, indent=1))
    return bilan


# ---------- page de vérification (appelée par l'appli) ----------

def dossier_sur(arrivee: Path, nom: str) -> Path:
    """Le dossier d'un artiste de l'arrivée, jamais ailleurs (pas de « .. », pas de sous-dossier)."""
    if not nom or "/" in nom or nom in (".", "..") or nom.startswith("@"):
        raise ValueError("Artiste inconnu.")
    d = arrivee / nom
    if d.resolve().parent != arrivee.resolve() or not d.is_dir():
        raise ValueError("Artiste inconnu.")
    return d


def sauvegarder(d: Path, fichier: str, donnees: Path):
    """Copie l'image actuelle dans data/sauvegardes/arrivee/<date>/<artiste>/ avant de la remplacer ou de la retirer."""
    src = d / fichier
    if src.exists():
        cible = donnees.parent / "sauvegardes" / "arrivee" / datetime.now().strftime("%Y-%m-%d") / d.name
        cible.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, cible / f"{datetime.now().strftime('%H%M%S')}-{fichier}")


def poser(d: Path, emp: str, octets: bytes, donnees: Path):
    """Remplace l'image d'un emplacement (l'ancienne est sauvegardée d'abord ; la nouvelle est déjà entièrement récupérée)."""
    fichier = EMPLACEMENTS[emp][0]
    for ancien in set(filter(None, [present(d)[emp], fichier])):
        sauvegarder(d, ancien, donnees)
        if ancien != fichier:
            (d / ancien).unlink(missing_ok=True)
    tmp = d / (fichier + ".partiel")
    tmp.write_bytes(octets)
    os.replace(tmp, d / fichier)


def retirer(d: Path, emp: str, donnees: Path):
    nom = present(d)[emp]
    if nom:
        sauvegarder(d, nom, donnees)
        (d / nom).unlink()


def miniature(chemin: Path, cache: Path, largeur: int = 320) -> Path:
    """Petite version JPEG d'une image (gardée tant que l'image ne change pas) : la page liste des centaines d'artistes au téléphone."""
    from PIL import Image
    st = chemin.stat()
    cle = f"{hashlib.sha1(str(chemin).encode()).hexdigest()[:16]}-{int(st.st_mtime)}-{st.st_size}-{largeur}.jpg"
    cible = cache / cle
    if not cible.exists():
        cache.mkdir(parents=True, exist_ok=True)
        im = Image.open(chemin)
        im.thumbnail((largeur, largeur * 2))
        if im.mode in ("RGBA", "LA", "P"):
            fond = Image.new("RGB", im.size, (40, 40, 44))
            im = im.convert("RGBA")
            fond.paste(im, mask=im.split()[-1])
            im = fond
        tampon = io.BytesIO()
        im.convert("RGB").save(tampon, "JPEG", quality=82)
        cible.write_bytes(tampon.getvalue())
    return cible
