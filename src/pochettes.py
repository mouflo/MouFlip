"""🎨 Pochettes des morceaux arrivés : contrôle et remplacement de la pochette des albums d'un dossier de musique (par défaut « Musique-arrivee »,
où un téléchargeur comme Downtify dépose ses morceaux, souvent avec une pochette fausse).

- Contrôle : la pochette actuelle (cover.jpg, sinon l'image intégrée au premier morceau) est comparée à celle que Deezer donne pour l'album
  du morceau (retrouvé par son code ISRC, sinon par artiste + album). Nettement différente = « douteuse ». Le résultat est gardé tant que la
  pochette ne change pas.
- Propositions : Deezer, fanart.tv (pochettes de l'album par son groupe de sorties MusicBrainz), Cover Art Archive, iTunes, et les images ajoutées
  à la main (fichier ou adresse d'Internet).
- Remplacement : seulement une image PROPOSÉE pour cet album (jamais une adresse libre envoyée par la page) ; l'image est téléchargée et vérifiée
  AVANT de toucher quoi que ce soit ; l'ancienne cover.jpg est sauvegardée ; l'image est intégrée à chaque morceau par mutagen (le son n'est pas
  réécrit : vérifié par une empreinte du flux audio avant et après, sinon le morceau n'est pas remplacé) ; rien n'est supprimé."""
import hashlib
import io
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import requests
from PIL import Image, ImageOps, ImageStat, UnidentifiedImageError

logger = logging.getLogger(__name__)

EXT_AUDIO = (".m4a", ".mp3", ".flac")
IGNORES = {"@eaDir", "#recycle", ".metadata", "lost+found"}
UA = "MouFlip/0.1 (appli personnelle de rangement de clips)"
MIN_COTE, MAX_COTE, MAX_OCTETS = 300, 3000, 15 * 1024 * 1024
SEUIL_FORME, SEUIL_COULEUR = 0.30, 0.18          # au-delà : pochettes différentes (mesuré sur 45 albums : mêmes ≤ 0,04, fausses ≥ 0,33)
DUREE_CANDIDATS = 24 * 3600

_CFG = {"racine": None, "dossier": None, "fanart": None, "couvertures": None, "telecharger": None, "mb": None}
_verrou = threading.Lock()
_CONTROLE = {"en_cours": False, "fait": 0, "total": 0, "douteuses": 0, "fin": 0, "erreur": ""}


class PochetteErreur(Exception):
    pass


def configurer(dossier_donnees, racine_fn, fanart_fn=None, couvertures_fn=None, telecharger_fn=None, mb_fn=None):
    """racine_fn() -> dossier à surveiller ; fanart_fn(mbid) -> images_fanart ; couvertures_fn(rg, artiste, album) -> [{url, source}] ;
    telecharger_fn(url) -> (octets, nom) (adresse publique vérifiée) ; mb_fn(url, params) -> JSON de MusicBrainz (requêtes espacées)."""
    _CFG.update(dossier=Path(dossier_donnees), racine=racine_fn, fanart=fanart_fn, couvertures=couvertures_fn, telecharger=telecharger_fn, mb=mb_fn)
    Path(dossier_donnees).mkdir(parents=True, exist_ok=True)


# ------------------------------------------------------------------ petits outils
def _racine() -> Path:
    return Path(_CFG["racine"]())


def _id(rel: str) -> str:
    return hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12]


def _lire(nom: str, defaut):
    try:
        return json.loads((_CFG["dossier"] / nom).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaut


def _ecrire(nom: str, data):
    p = _CFG["dossier"] / nom
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _morceaux(dossier: Path) -> list:
    try:
        return sorted(f for f in dossier.iterdir() if f.is_file() and f.suffix.lower() in EXT_AUDIO and not f.name.startswith("."))
    except OSError:
        return []


def tags(fichier: Path) -> dict:
    """{artiste, album, isrc} lus dans le morceau (MP4, MP3 ou FLAC) ; vide si illisible."""
    from mutagen import File as MFile
    try:
        m = MFile(str(fichier))
    except Exception:
        return {}
    if m is None or m.tags is None:
        return {}
    t, sortie = m.tags, {}

    def premier(v):
        if v is None:
            return ""
        if hasattr(v, "text"):                                       # trame ID3
            v = v.text
        if isinstance(v, (list, tuple)):
            v = v[0] if v else ""
        if isinstance(v, bytes):                                     # valeur libre MP4 (ISRC…)
            v = v.decode("utf-8", "replace")
        return str(v).strip()
    if fichier.suffix.lower() == ".m4a":
        sortie["artiste"] = premier(t.get("aART")) or premier(t.get("\xa9ART"))
        sortie["album"] = premier(t.get("\xa9alb"))
        sortie["isrc"] = next((premier(v) for k, v in t.items() if k.upper().endswith(":ISRC")), "")
    elif fichier.suffix.lower() == ".mp3":
        sortie["artiste"] = premier(t.get("TPE2")) or premier(t.get("TPE1"))
        sortie["album"] = premier(t.get("TALB"))
        sortie["isrc"] = premier(t.get("TSRC"))
    else:
        sortie["artiste"] = premier(t.get("albumartist")) or premier(t.get("artist"))
        sortie["album"] = premier(t.get("album"))
        sortie["isrc"] = premier(t.get("isrc"))
    return {k: v for k, v in sortie.items() if v}


def image_integree(fichier: Path) -> bytes:
    from mutagen import File as MFile
    try:
        m = MFile(str(fichier))
    except Exception:
        return b""
    if m is None:
        return b""
    if fichier.suffix.lower() == ".m4a":
        covr = (m.tags or {}).get("covr") or []
        return bytes(covr[0]) if covr else b""
    if fichier.suffix.lower() == ".mp3":
        apic = (m.tags.getall("APIC") if m.tags else [])
        return apic[0].data if apic else b""
    pics = getattr(m, "pictures", None) or []
    return pics[0].data if pics else b""


def pochette_actuelle(dossier: Path) -> bytes:
    cov = dossier / "cover.jpg"
    try:
        if cov.is_file():
            return cov.read_bytes()
    except OSError:
        pass
    for f in _morceaux(dossier)[:1]:
        return image_integree(f)
    return b""


def _signature(dossier: Path) -> str:
    cov = dossier / "cover.jpg"
    try:
        st = cov.stat()
        return f"{int(st.st_mtime)}-{st.st_size}"
    except OSError:
        return "sans-cover"


def _image(octets: bytes):
    try:
        im = Image.open(io.BytesIO(octets))
        im.load()
        return im
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError):
        return None


def est_vide(im) -> bool:
    """L'image « pas de pochette » de Deezer (un rond gris sur fond gris clair) : son CDN la renvoie parfois à la place de la vraie."""
    g = im.convert("L").resize((64, 64))
    st = ImageStat.Stat(g)
    return st.stddev[0] < 14 and st.mean[0] > 170


def ecart(a, b) -> tuple:
    """(forme, couleur) entre 0 et 1 : 0 = même image (à la taille et à la compression près)."""
    def emp(im):
        g = im.convert("L").resize((16, 16), Image.LANCZOS)
        px = list(g.tobytes())
        m = sum(px) / len(px)
        return [p > m for p in px], list(im.convert("RGB").resize((8, 8), Image.LANCZOS).tobytes())
    (ha, ca), (hb, cb) = emp(a), emp(b)
    forme = sum(x != y for x, y in zip(ha, hb)) / len(ha)
    couleur = sum(abs(p - q) for p, q in zip(ca, cb)) / (64 * 3 * 255)
    return round(forme, 3), round(couleur, 3)


def differente(a, b) -> bool:
    f, c = ecart(a, b)
    return f > SEUIL_FORME or c > SEUIL_COULEUR


# ------------------------------------------------------------------ les albums
def _albums_bruts() -> list:
    racine = _racine()
    sortie = []
    if not racine.is_dir():
        return sortie
    for art in sorted(racine.iterdir(), key=lambda p: p.name.lower()):
        if not art.is_dir() or art.name in IGNORES or art.name.startswith("."):
            continue
        try:
            sous = sorted(art.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for alb in sous:
            if alb.is_dir() and alb.name not in IGNORES and _morceaux(alb):
                rel = f"{art.name}/{alb.name}"
                sortie.append({"id": _id(rel), "rel": rel, "dossier": alb, "artiste": art.name, "album": alb.name})
    return sortie


def _trouver(aid: str) -> dict:
    for a in _albums_bruts():
        if a["id"] == aid:
            return a
    raise PochetteErreur("Album introuvable (déplacé ou supprimé ?).")


def lister() -> dict:
    etat = _lire("etat.json", {})
    albums = []
    for a in _albums_bruts():
        e = etat.get(a["id"]) or {}
        sig = _signature(a["dossier"])
        controle = e.get("sig") == sig
        albums.append({"id": a["id"], "rel": a["rel"], "artiste": a["artiste"], "album": a["album"], "morceaux": len(_morceaux(a["dossier"])),
                       "cover": (a["dossier"] / "cover.jpg").is_file(),
                       "statut": (e.get("statut") if controle else "a_controler"), "choisie": bool(e.get("choisie")) and controle})
    return {"racine": str(_racine()), "existe": _racine().is_dir(), "albums": albums, "controle": dict(_CONTROLE)}


# ------------------------------------------------------------------ Deezer
def _deezer(chemin, params=None):
    for essai in range(3):
        try:
            r = requests.get("https://api.deezer.com" + chemin, params=params, timeout=15, headers={"User-Agent": UA})
            d = r.json()
        except (requests.RequestException, ValueError):
            time.sleep(1.5)
            continue
        if isinstance(d, dict) and d.get("error"):
            if (d["error"] or {}).get("code") == 4:                    # quota : courte pause
                time.sleep(3)
                continue
            return None
        return d
    return None


def album_deezer(isrc: str, artiste: str, album: str) -> dict:
    """{titre, cover} de l'album Deezer du morceau : par ISRC d'abord, sinon recherche artiste + album (nom identique exigé)."""
    if isrc:
        d = _deezer(f"/track/isrc:{isrc}") or {}
        a = d.get("album") or {}
        if a.get("cover_xl"):
            return {"titre": a.get("title", ""), "cover": a["cover_xl"], "cover_big": a.get("cover_big", "")}
    if artiste and album:
        d = _deezer("/search/album", {"q": f"{artiste} {album}", "limit": 10}) or {}   # la syntaxe artist:"…" album:"…" ne trouve souvent rien
        voulu, art = album.casefold().strip(), artiste.casefold().strip()
        for a in d.get("data") or []:
            nom_art = ((a.get("artist") or {}).get("name") or "").casefold().strip()
            meme_artiste = art in ("various artists", "artistes divers") or nom_art == art or (len(art) >= 4 and (art in nom_art or nom_art in art))
            if (a.get("title") or "").casefold().strip() == voulu and meme_artiste and a.get("cover_xl"):
                return {"titre": a["title"], "cover": a["cover_xl"], "cover_big": a.get("cover_big", "")}
    return {}


def _telecharger_image(url: str):
    """(octets, image) d'une adresse d'image proposée, ou (b"", None). L'image vide de Deezer est refusée."""
    for essai in range(2):
        try:
            r = requests.get(url, timeout=20, headers={"User-Agent": UA})
        except requests.RequestException:
            continue
        if r.status_code == 200 and r.content and len(r.content) <= MAX_OCTETS:
            im = _image(r.content)
            if im is not None and not est_vide(im):
                return r.content, im
        time.sleep(1)
    return b"", None


def _image_deezer(info: dict):
    for u in (info.get("cover"), info.get("cover_big")):
        if u:
            octets, im = _telecharger_image(u)
            if im is not None:
                return u, im
    return "", None


# ------------------------------------------------------------------ contrôle
def controler_un(a: dict) -> dict:
    morceaux = _morceaux(a["dossier"])
    t = tags(morceaux[0]) if morceaux else {}
    info = album_deezer(t.get("isrc", ""), t.get("artiste", a["artiste"]), t.get("album", a["album"]))
    sig = _signature(a["dossier"])
    actuelle = _image(pochette_actuelle(a["dossier"]))
    if not info:
        return {"sig": sig, "statut": "inconnue" if actuelle else "absente"}
    url, ref = _image_deezer(info)
    if ref is None:
        return {"sig": sig, "statut": "inconnue" if actuelle else "absente", "deezer": ""}
    if actuelle is None:
        return {"sig": sig, "statut": "absente", "deezer": url}
    f, c = ecart(actuelle, ref)
    return {"sig": sig, "statut": "douteuse" if (f > SEUIL_FORME or c > SEUIL_COULEUR) else "ok", "deezer": url, "ecart": [f, c]}


def controler(tout: bool = False) -> bool:
    """Lance le contrôle en arrière-plan (un seul à la fois). tout=False : seulement les albums pas encore contrôlés ou dont la pochette a changé."""
    with _verrou:
        if _CONTROLE["en_cours"]:
            return False
        _CONTROLE.update(en_cours=True, fait=0, total=0, douteuses=0, erreur="")
    threading.Thread(target=_controler, args=(tout,), daemon=True).start()
    return True


def _controler(tout: bool):
    try:
        etat = _lire("etat.json", {})
        albums = [a for a in _albums_bruts() if tout or (etat.get(a["id"]) or {}).get("sig") != _signature(a["dossier"])]
        _CONTROLE["total"] = len(albums)
        for a in albums:
            try:
                r = controler_un(a)
            except Exception as e:                                   # un album illisible n'arrête pas le reste
                logger.warning("Contrôle de pochette impossible pour %s : %s", a["rel"], e)
                r = {"sig": _signature(a["dossier"]), "statut": "inconnue"}
            ancien = etat.get(a["id"]) or {}
            if ancien.get("choisie") and ancien.get("sig") == r["sig"]:
                r["choisie"] = True
            etat[a["id"]] = r
            _ecrire("etat.json", etat)
            _CONTROLE["fait"] += 1
            if r["statut"] in ("douteuse", "absente"):
                _CONTROLE["douteuses"] += 1
            time.sleep(0.25)                                         # Deezer : 50 requêtes / 5 s au plus
    except Exception as e:
        logger.exception("Contrôle des pochettes interrompu")
        _CONTROLE["erreur"] = str(e)[:200]
    finally:
        _CONTROLE.update(en_cours=False, fin=time.time())


# ------------------------------------------------------------------ propositions
def _fichier_cands(aid):
    return f"candidats/{aid}.json"


def _perso_dir(aid) -> Path:
    return _CFG["dossier"] / "perso" / aid


def _persos(aid) -> list:
    d = _perso_dir(aid)
    if not d.is_dir():
        return []
    return [{"url": f"perso:{p.name}", "source": "toi", "apercu": f"/api/pochettes/{aid}/perso/{p.name}"}
            for p in sorted(d.glob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)]


def _groupe_de_sorties(artiste: str, album: str) -> tuple:
    """(rg, mbid de l'artiste) d'après MusicBrainz (nom d'album identique exigé), ou ("", "")."""
    if not _CFG["mb"] or not artiste or not album:
        return "", ""
    try:
        d = _CFG["mb"]("https://musicbrainz.org/ws/2/release-group/",
                       {"query": f'releasegroup:"{album}" AND artist:"{artiste}"', "fmt": "json", "limit": 5}) or {}
    except Exception:
        return "", ""
    voulu = album.casefold().strip()
    for g in d.get("release-groups") or []:
        if (g.get("title") or "").casefold().strip() == voulu:
            ac = (g.get("artist-credit") or [{}])[0]
            return g.get("id", ""), ((ac.get("artist") or {}).get("id", "") if isinstance(ac, dict) else "")
    return "", ""


def candidats(aid: str, actualiser: bool = False) -> list:
    """[{url, source, apercu?}] : Deezer, fanart.tv, Cover Art Archive, iTunes, puis les images ajoutées à la main. Gardé 24 h."""
    a = _trouver(aid)
    cache = _lire(_fichier_cands(aid), None)
    if cache and not actualiser and time.time() - cache.get("quand", 0) < DUREE_CANDIDATS:
        liste = cache["liste"]
    else:
        morceaux = _morceaux(a["dossier"])
        t = tags(morceaux[0]) if morceaux else {}
        artiste, album = t.get("artiste", a["artiste"]), t.get("album", a["album"])
        liste, vus = [], set()

        def ajouter(url, source):
            if url and url not in vus:
                vus.add(url)
                liste.append({"url": url, "source": source})
        info = album_deezer(t.get("isrc", ""), artiste, album)
        url, _im = _image_deezer(info) if info else ("", None)
        ajouter(url, "Deezer")
        rg, mbid = _groupe_de_sorties(artiste, album)
        if mbid and _CFG["fanart"]:
            try:
                f = _CFG["fanart"](mbid) or {}
                for u in ((f.get("albums") or {}).get(rg) or {}).get("couverture_liste", []):
                    ajouter(u, "fanart.tv")
            except Exception:
                pass
        if _CFG["couvertures"]:
            try:
                for c in _CFG["couvertures"](rg, artiste, album) or []:
                    ajouter(c.get("url"), c.get("source", ""))
            except Exception:
                pass
        _ecrire(_fichier_cands(aid), {"quand": time.time(), "liste": liste, "rg": rg})
    return liste + _persos(aid)


def fiche(aid: str, actualiser: bool = False) -> dict:
    a = _trouver(aid)
    etat = (_lire("etat.json", {}).get(aid) or {})
    morceaux = _morceaux(a["dossier"])
    return {"id": aid, "rel": a["rel"], "artiste": a["artiste"], "album": a["album"], "morceaux": [m.name for m in morceaux],
            "tags": tags(morceaux[0]) if morceaux else {}, "statut": etat.get("statut") if etat.get("sig") == _signature(a["dossier"]) else "a_controler",
            "a_pochette": bool(pochette_actuelle(a["dossier"])), "candidats": candidats(aid, actualiser)}


def ajouter_perso(aid: str, octets: bytes = b"", lien: str = "") -> dict:
    """Une image ajoutée à la main (fichier ou adresse d'Internet), vérifiée et gardée pour cet album ; elle devient une proposition."""
    _trouver(aid)
    if lien:
        if not _CFG["telecharger"]:
            raise PochetteErreur("Téléchargement d'images indisponible.")
        try:
            octets, _nom = _CFG["telecharger"](lien)
        except Exception as e:
            raise PochetteErreur(str(e))
    contenu = preparer(octets)
    d = _perso_dir(aid)
    d.mkdir(parents=True, exist_ok=True)
    nom = hashlib.sha1(contenu).hexdigest()[:12] + ".jpg"
    (d / nom).write_bytes(contenu)
    return fiche(aid)


def chemin_perso(aid: str, nom: str) -> Path | None:
    p = _perso_dir(aid) / nom
    return p if (p.parent == _perso_dir(aid) and p.suffix == ".jpg" and p.is_file()) else None


def preparer(octets: bytes) -> bytes:
    """Vérifie l'image et la rend en JPEG carré-ou-pas, 300 à 3000 px. Lève PochetteErreur."""
    if not octets or len(octets) > MAX_OCTETS:
        raise PochetteErreur("Image vide ou trop grosse (15 Mo au plus).")
    im = _image(octets)
    if im is None:
        raise PochetteErreur("Ce fichier n'est pas une image lisible (JPEG, PNG, WebP…).")
    im = ImageOps.exif_transpose(im)
    if min(im.size) < MIN_COTE:
        raise PochetteErreur(f"Image trop petite ({im.size[0]}×{im.size[1]} px) : au moins {MIN_COTE} px de côté.")
    if est_vide(im):
        raise PochetteErreur("C'est l'image « pas de pochette » de Deezer, pas une vraie pochette.")
    if max(im.size) > MAX_COTE:
        im.thumbnail((MAX_COTE, MAX_COTE), Image.LANCZOS)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        fond = Image.new("RGB", im.size, (0, 0, 0))
        fond.paste(im, mask=im.split()[-1])
        im = fond
    else:
        im = im.convert("RGB")
    tampon = io.BytesIO()
    im.save(tampon, "JPEG", quality=93, optimize=True)
    return tampon.getvalue()


# ------------------------------------------------------------------ remplacement
def empreinte_audio(fichier: Path) -> str:
    """Empreinte du flux audio seul (sans les infos ni l'image) : identique avant et après = le son n'a pas été touché."""
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", str(fichier), "-map", "0:a", "-c", "copy", "-f", "md5", "-"],
                       capture_output=True, text=True, timeout=300)
    if p.returncode != 0 or "MD5=" not in p.stdout:
        raise PochetteErreur(f"Son illisible dans {fichier.name}.")
    return p.stdout.strip().split("MD5=")[-1]


def integrer(fichier: Path, jpeg: bytes):
    """Pose l'image dans les infos du morceau (mutagen : seules les infos sont réécrites)."""
    ext = fichier.suffix.lower()
    if ext == ".m4a":
        from mutagen.mp4 import MP4, MP4Cover
        m = MP4(str(fichier))
        if m.tags is None:
            m.add_tags()
        m.tags["covr"] = [MP4Cover(jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
        m.save()
    elif ext == ".mp3":
        from mutagen.id3 import APIC, ID3, ID3NoHeaderError
        try:
            t = ID3(str(fichier))
        except ID3NoHeaderError:
            t = ID3()
        t.delall("APIC")
        t.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=jpeg))
        t.save(str(fichier))
    elif ext == ".flac":
        from mutagen.flac import FLAC, Picture
        m = FLAC(str(fichier))
        m.clear_pictures()
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/jpeg", jpeg
        im = _image(jpeg)
        if im is not None:
            pic.width, pic.height, pic.depth = im.size[0], im.size[1], 24
        m.add_picture(pic)
        m.save()
    else:
        raise PochetteErreur(f"Format non pris en charge : {fichier.name}")


def appliquer(aid: str, url: str) -> dict:
    """Remplace la pochette de l'album par une image PROPOSÉE (url d'une proposition ou « perso:… »)."""
    a = _trouver(aid)
    proposees = {c["url"]: c for c in candidats(aid)}
    if url not in proposees:
        raise PochetteErreur("Cette image n'est pas une proposition pour cet album.")
    if url.startswith("perso:"):
        p = chemin_perso(aid, url.split(":", 1)[1])
        if not p:
            raise PochetteErreur("Image introuvable.")
        octets = p.read_bytes()
    else:
        octets, im = _telecharger_image(url)
        if im is None:
            raise PochetteErreur("Impossible de récupérer cette image (le site ne l'a pas donnée). Réessaie dans un instant.")
    jpeg = preparer(octets)                                          # tout est vérifié AVANT de toucher aux fichiers
    dossier = a["dossier"]
    sauvegarde = _CFG["dossier"].parent / "sauvegardes" / "pochettes" / datetime.now().strftime("%Y%m%d-%H%M%S") / a["rel"]
    ancienne = pochette_actuelle(dossier)
    if ancienne:
        sauvegarde.mkdir(parents=True, exist_ok=True)
        (sauvegarde / "cover.jpg").write_bytes(ancienne)
    faits, erreurs = [], []
    with tempfile.TemporaryDirectory(prefix="mouflip-pochette-") as tmp:
        for f in _morceaux(dossier):
            copie = Path(tmp) / ("m" + f.suffix.lower())
            try:
                shutil.copyfile(f, copie)
                avant = empreinte_audio(copie)
                integrer(copie, jpeg)
                if empreinte_audio(copie) != avant:
                    raise PochetteErreur("le son aurait changé : morceau laissé tel quel")
                provisoire = f.with_name(f".{f.name}.mouflip")
                shutil.copyfile(copie, provisoire)
                os.replace(provisoire, f)
                faits.append(f.name)
            except Exception as e:
                erreurs.append(f"{f.name} : {e}")
                try:
                    f.with_name(f".{f.name}.mouflip").unlink(missing_ok=True)
                except OSError:
                    pass
    provisoire = dossier / ".cover.jpg.mouflip"
    provisoire.write_bytes(jpeg)
    os.replace(provisoire, dossier / "cover.jpg")
    etat = _lire("etat.json", {})
    etat[aid] = {**(etat.get(aid) or {}), "sig": _signature(dossier), "statut": "ok", "choisie": True}
    _ecrire("etat.json", etat)
    return {"faits": faits, "erreurs": erreurs, "sauvegarde": str(sauvegarde) if ancienne else ""}
