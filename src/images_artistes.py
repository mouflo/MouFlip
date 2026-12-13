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
REPRISE_PANNE = 2 * 3600         # une panne : on réessaie 2 h plus tard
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


METADATA_DOWNTIFY = Path(os.environ.get("ARRIVEE", "/mnt/mouflosyno/Emby-Media/Musique-arrivee")) / ".metadata"
URL_DOWNTIFY = "/api/arrivee/downtify?n="


def _nom_downtify(d: Path) -> str:
    """Nom sous lequel Downtify range le profil de l'artiste (nom du dossier, sinon artiste de l'album écrit dans les morceaux)."""
    images = METADATA_DOWNTIFY / "ArtistImage"
    if not images.is_dir():
        return ""
    noms = {f.stem.casefold(): f.stem for f in images.glob("*.jpg")} | \
           {f.stem.casefold(): f.stem for f in (METADATA_DOWNTIFY / "ArtistData").glob("*.json")}
    essais = [d.name]
    for f in _audios(d)[:3]:
        a = _tags_bruts(f).get("artiste")
        if a:
            essais.append(a)
    return next((noms[e.casefold()] for e in essais if e.casefold() in noms), "")


def profil_downtify(d: Path) -> dict:
    """{photo: chemin ou "", bio: texte ou "", nom} : ce que Downtify a déjà enregistré pour l'artiste (photo Spotify/YouTube Music,
    bio Apple Music/Deezer dans la langue de son interface). Lecture seule."""
    nom = _nom_downtify(d)
    if not nom:
        return {"photo": "", "bio": "", "nom": ""}
    photo = METADATA_DOWNTIFY / "ArtistImage" / f"{nom}.jpg"
    try:
        bio = (json.loads((METADATA_DOWNTIFY / "ArtistData" / f"{nom}.json").read_text()).get("bio") or "").strip()
    except (OSError, ValueError):
        bio = ""
    return {"photo": str(photo) if photo.exists() else "", "bio": bio, "nom": nom}


def photo_downtify(nom: str) -> Path | None:
    p = METADATA_DOWNTIFY / "ArtistImage" / f"{nom}.jpg"
    return p if "/" not in nom and nom not in (".", "..") and p.is_file() else None


def telecharger(url: str, type_: str) -> tuple[bytes, str]:
    if url.startswith(URL_DOWNTIFY):                         # photo enregistrée par Downtify : lue sur le disque
        from urllib.parse import unquote
        p = photo_downtify(unquote(url[len(URL_DOWNTIFY):]))
        if not p:
            raise images_perso.ImageError("Photo de Downtify introuvable.")
        return images_perso.preparer(type_, p.read_bytes())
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


def _ajouter_downtify(cands: dict, prof: dict) -> dict:
    """La photo de Downtify devient une proposition de portrait, après celles de fanart.tv et TheAudioDB."""
    if prof.get("photo"):
        from urllib.parse import quote
        cands.setdefault("vignette", []).append({"url": URL_DOWNTIFY + quote(prof["nom"]), "source": "Downtify"})
    return cands


def equiper(d: Path, mbid: str, chemin_final: str) -> dict:
    """Pose les images manquantes d'un artiste (jamais de remplacement). Retourne la fiche à garder."""
    infos = candidats(mbid)
    prof = profil_downtify(d)
    cands = _ajouter_downtify(infos["candidats"], prof)
    if prof["bio"] and infos["bio"][1] != "fr":              # bio française de Downtify avant une bio en anglais
        infos["bio"] = (prof["bio"], "fr", "Downtify")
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


class Introuvable(Exception):
    pass


def equiper_downtify_seul(d: Path, chemin_final: str) -> dict:
    """Artiste introuvable sur MusicBrainz : portrait et bio d'après Downtify s'il en a (jamais de remplacement)."""
    prof = profil_downtify(d)
    poses = {}
    if prof["photo"] and not present(d)["vignette"]:
        try:
            octets, _ = images_perso.preparer("vignette", Path(prof["photo"]).read_bytes())
            (d / "folder.jpg").write_bytes(octets)
            poses["vignette"] = {"url": URL_DOWNTIFY + prof["nom"], "source": "Downtify"}
        except (OSError, images_perso.ImageError):
            pass
    if prof["bio"] and not (d / "artist.nfo").exists():
        (d / "artist.nfo").write_text(nfo.nfo_artiste(d.name, "", "", "", "", prof["bio"], "", chemin_final, genre_defaut=""), encoding="utf-8")
    cands = _ajouter_downtify({}, prof)
    return {"poses": poses, "candidats": cands, "manque": [e for e, v in present(d).items() if not v],
            "bio_source": "Downtify" if prof["bio"] else "", "bio_langue": "fr" if prof["bio"] else ""}


def _albums_du_dossier(d: Path) -> set:
    from src.noms import normaliser
    return {normaliser(x.name) for x in d.iterdir() if x.is_dir() and not x.name.startswith(("@", "."))} - {""}


def mbid_par_nom(d: Path) -> tuple[str, str]:
    """(identifiant, comment) pour un artiste dont les morceaux n'ont pas d'identifiant MusicBrainz : recherche par son NOM.
    Un artiste du même nom (ou alias) dont un album porte le nom d'un dossier d'album : « nom et album » (sûr) ; sinon un seul
    artiste de ce nom : « nom seul » (à vérifier). Plusieurs homonymes sans album commun, ou aucun : Introuvable."""
    from src.noms import normaliser
    exacts = [a for a in sources.chercher_groupes(d.name, limite=10) if a.get("exact")]
    if not exacts:
        raise Introuvable("aucun artiste de ce nom sur MusicBrainz")
    albums = _albums_du_dossier(d)
    if albums:
        bons = []
        for a in exacts[:5]:
            rgs = sources._get(f"{sources.MB}/release-group", {"artist": a["mbid"], "limit": 100, "fmt": "json"}) or {}
            titres = {normaliser(r.get("title", "")) for r in rgs.get("release-groups", [])}
            if albums & titres:
                bons.append(a)
        if len(bons) == 1:
            return bons[0]["mbid"], "nom et album"
    if len(exacts) == 1:
        return exacts[0]["mbid"], "nom seul"
    raise Introuvable(f"{len(exacts)} artistes portent ce nom sur MusicBrainz : colle l'adresse de sa fiche")


def maj_fiche(donnees: Path, nom: str, fiche: dict | None):
    """Écrit (ou retire) la fiche d'un artiste dans artistes.json sous verrou : l'appli et le passage automatique y écrivent tous deux."""
    import fcntl
    donnees.mkdir(parents=True, exist_ok=True)
    with open(donnees / "artistes.verrou", "w") as v:
        fcntl.flock(v, fcntl.LOCK_EX)
        fic = donnees / "artistes.json"
        fiches = _lire(fic, {})
        if fiche is None:
            fiches.pop(nom, None)
        else:
            fiches[nom] = fiche
        tmp = fic.with_suffix(".partiel")
        tmp.write_text(json.dumps(fiches, ensure_ascii=False, indent=1))
        os.replace(tmp, fic)


def chercher_un(d: Path, musique: Path, donnees: Path, mbid: str = "") -> dict:
    """Recherche des images d'UN artiste tout de suite (bouton de la page) ; mbid donné = fiche MusicBrainz choisie par elle."""
    f = _lire(donnees / "artistes.json", {}).get(d.name) or {}
    comment = "fiche choisie" if mbid else ""
    try:
        if not mbid:
            mbid = mbid_du_dossier(d)
            comment = "identifiant des morceaux" if mbid else ""
        if not mbid:
            mbid, comment = mbid_par_nom(d)
        r = equiper(d, mbid, str(musique / d.name))
        r["trouve_par"] = comment
    except Introuvable as e:
        r = {**{k: v for k, v in f.items() if k not in ("erreur",)}, "introuvable": str(e), "essai": time.time()}
        r.update(equiper_downtify_seul(d, str(musique / d.name)))   # introuvable ailleurs : la photo et la bio de Downtify quand même
    except Exception as e:                                   # panne d'une source : jamais « rien trouvé »
        r = {**f, "mbid": mbid, "erreur": f"{e.__class__.__name__}: {e}"[:200], "essai": time.time()}
    maj_fiche(donnees, d.name, r)
    return r


def _a_chercher(f: dict) -> bool:
    maintenant = time.time()
    if f.get("erreur"):
        return maintenant - (f.get("essai") or 0) >= REPRISE_PANNE
    if f.get("introuvable"):
        return maintenant - (f.get("essai") or 0) >= REPRISE_MANQUE
    if f.get("quand"):
        return bool(f.get("manque")) and maintenant - f["quand"] >= REPRISE_MANQUE
    return True


def _progression(donnees: Path, **etat):
    (donnees / "images_etat.json").write_text(json.dumps(etat, ensure_ascii=False))


def passage(arrivee: Path, musique: Path, donnees: Path, journal=print) -> dict:
    """Équipe les nouveaux artistes de l'arrivée (fiches dans data/arrivee/artistes.json, avancement dans images_etat.json)."""
    fiches = _lire(donnees / "artistes.json", {})
    dossiers = [x for x in sorted(arrivee.iterdir()) if x.is_dir() and not x.name.startswith(("@", "."))
                and not (musique / x.name).exists()]              # artiste déjà dans la Musique : il a ses images
    a_faire = [d for d in dossiers if _a_chercher(fiches.get(d.name) or {})]
    debut = time.time()
    bilan = {}
    for k, d in enumerate(dossiers):
        try:
            pochettes = pochettes_albums(d, musique)
        except Exception as e:
            pochettes = []
            journal(f"pochettes {d.name} : {e}")
        if pochettes:
            journal(f"pochette            {d.name} : {', '.join(pochettes)}")
    for k, d in enumerate(a_faire):
        _progression(donnees, debut=debut, fait=k, total=len(a_faire), artiste=d.name)
        r = chercher_un(d, musique, donnees)
        cle = "erreur" if r.get("erreur") else ("introuvable" if r.get("introuvable") else "equipe")
        bilan[cle] = bilan.get(cle, 0) + 1
        if r.get("erreur") or r.get("introuvable"):
            journal(f"images {cle:13} {d.name} : {r.get('erreur') or r.get('introuvable')}")
        elif r.get("poses"):
            journal(f"images              {d.name} : {', '.join(NOMS[e] for e in r['poses'])}"
                    + (f" (manque : {', '.join(NOMS[e] for e in r['manque'])})" if r["manque"] else "")
                    + (f" [trouvé par {r['trouve_par']}]" if r.get("trouve_par", "").startswith("nom") else ""))
    _progression(donnees, debut=debut, fin=time.time(), fait=len(a_faire), total=len(a_faire), bilan=bilan)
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
