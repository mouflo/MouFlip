"""Fusion d'artistes en double dans Emby (« (G)I-DLE », « (G)I-DLE (여자)아이들 », « i-dle » : trois artistes pour un seul groupe).

Emby crée un artiste par NOM écrit dans les fichiers (artiste, artiste de l'album, liste « Artists »), pas par dossier. Fusionner =
réécrire ces noms dans les fichiers (morceaux de la Musique et de Musique-arrivee, .nfo des clips) pour qu'ils portent tous le nom
choisi, puis demander à Emby de relire ces fichiers. Rien n'est déplacé ni renommé.

Chaque fusion est notée dans data/fusions/journal.jsonl (valeurs d'avant) : elle peut être annulée. Les anciens noms sont retenus
(data/fusions/alias.json) : le rangement de Musique-arrivee écrit ensuite directement le nom choisi."""
import json
import re
import time
from pathlib import Path

from mutagen import File as MFile
from mutagen.id3 import ID3, TXXX
from mutagen.mp4 import MP4, MP4FreeForm

RACINES = (Path("/mnt/mouflosyno/Emby-Media/Musique"), Path("/mnt/mouflosyno/Emby-Media/Musique-arrivee"),
           Path("/mnt/mouflosyno/Emby-Media/Video clip"))
_SEP = re.compile(r"(\s*(?:,|;|&|/|\bfeat\.?|\bft\.?|\bx\b|\bvs\.?|\bwith\b)\s*)", re.I)
_DOSSIER = {"d": Path(__file__).resolve().parent.parent / "data" / "fusions"}


def configurer(dossier: Path):
    _DOSSIER["d"] = Path(dossier)


def _cle(nom: str) -> str:
    return re.sub(r"\s+", " ", (nom or "").strip()).casefold()


def remplacer(texte: str, anciens: set, nouveau: str) -> str:
    """Remplace un nom d'artiste entier (seul, ou un des noms d'un « A, B feat. C ») ; jamais un morceau de nom."""
    if _cle(texte) in anciens:
        return nouveau
    morceaux = _SEP.split(texte or "")
    return "".join(nouveau if i % 2 == 0 and _cle(m) in anciens else m for i, m in enumerate(morceaux))


# ---------- étiquettes ----------

_MP4 = ("\xa9ART", "aART", "soar", "soaa")
_MP4_LIBRE = ("----:com.apple.iTunes:ARTISTS", "----:com.apple.iTunes:Artists")
_ID3 = ("TPE1", "TPE2", "TSOP", "TSO2")
_ID3_LIBRE = ("TXXX:Artists", "TXXX:ARTISTS")
_VORBIS = ("artist", "albumartist", "artists")


def lire_noms(chemin: Path) -> dict:
    """{champ: [valeurs]} des champs d'artiste d'un morceau."""
    f = MFile(chemin)
    if f is None or f.tags is None:
        return {}
    t, sortie = f.tags, {}
    if isinstance(f, MP4):
        for k in _MP4:
            if k in t:
                sortie[k] = [str(v) for v in t[k]]
        for k in _MP4_LIBRE:
            if k in t:
                sortie[k] = [bytes(v).decode("utf-8", "ignore") for v in t[k]]
    elif isinstance(t, ID3):
        for k in _ID3 + _ID3_LIBRE:
            if k in t:
                sortie[k] = [str(v) for v in t[k].text]
    else:
        for k in _VORBIS:
            if k in t:
                sortie[k] = [str(v) for v in t[k]]
    return sortie


def ecrire_noms(chemin: Path, valeurs: dict):
    f = MFile(chemin)
    t = f.tags
    if isinstance(f, MP4):
        for k, v in valeurs.items():
            t[k] = [MP4FreeForm(x.encode()) for x in v] if k.startswith("----:") else v
    elif isinstance(t, ID3):
        for k, v in valeurs.items():
            if k.startswith("TXXX:"):
                t.setall(k, [TXXX(encoding=3, desc=k[5:], text=v)])
            else:
                t[k].text = v
                t[k].encoding = 3
    else:
        for k, v in valeurs.items():
            t[k] = v
    f.save()


def nouvelles_valeurs(noms: dict, anciens: set, nouveau: str) -> dict:
    """Seulement les champs qui changent ; un nom de tri (soar, TSOP…) qui portait un ancien nom prend le nouveau."""
    sortie = {}
    for k, v in noms.items():
        n = [remplacer(x, anciens, nouveau) for x in v]
        if n != v:
            sortie[k] = n
    return sortie


def nfo_artiste_clip(chemin: Path, anciens: set, nouveau: str) -> tuple[str, str] | None:
    """(avant, après) du .nfo d'un clip si une balise <artist> porte un ancien nom ; None sinon."""
    from xml.sax.saxutils import escape, unescape
    nfo = chemin.with_suffix(".nfo")
    if not nfo.exists():
        return None
    avant = nfo.read_text(encoding="utf-8", errors="replace")
    apres = re.sub(r"(<artist>)(.*?)(</artist>)",
                   lambda m: m.group(1) + escape(remplacer(unescape(m.group(2)), anciens, nouveau)) + m.group(3), avant)
    return (avant, apres) if apres != avant else None


# ---------- Emby ----------

def _sur(p: str) -> Path | None:
    chemin = Path(p or "")
    try:
        chemin = chemin.resolve()
    except OSError:
        return None
    return chemin if any(r in chemin.parents for r in RACINES) and chemin.is_file() else None


def doublons(emby) -> list[dict]:
    """Groupes d'artistes Emby qui ont le même identifiant MusicBrainz mais des noms différents."""
    vus, groupes = {}, {}
    for route in ("/Artists", "/Artists/AlbumArtists"):
        d = emby._request("GET", route, params={"Recursive": "true", "Fields": "ProviderIds", "Limit": "20000"}).json()
        for a in d.get("Items", []):
            vus[a["Id"]] = a
    for a in vus.values():
        mb = (a.get("ProviderIds") or {}).get("MusicBrainzArtist")
        if mb:
            groupes.setdefault(mb, []).append({"id": a["Id"], "nom": a.get("Name", "")})
    sortie = [{"mbid": mb, "artistes": sorted(l, key=lambda x: x["nom"].casefold()), "probable": probable([x["nom"] for x in l])}
              for mb, l in groupes.items() if len({_cle(x["nom"]) for x in l}) > 1
              and not any(_cle(x["nom"]) == "various artists" for x in l)]
    return sorted(sortie, key=lambda g: (not g["probable"], g["artistes"][0]["nom"].casefold()))


def _variantes(nom: str) -> set:
    """Écritures comparables d'un nom : sans la fin « (nom d'origine) », sans aucune parenthèse, sans ponctuation ni casse.
    « (G)I-DLE (여자)아이들 » → {gidle, idle} ; « Ailee (에일리) » → {ailee}."""
    plat = lambda t: re.sub(r"[\W_]+", "", t.casefold())
    sans_fin = re.sub(r"\s+\(.*$", "", nom or "")
    return {v for v in (plat(sans_fin), plat(re.sub(r"\([^)]*\)", "", sans_fin)), plat(re.sub(r"\([^)]*\)", "", nom or ""))) if v}


def probable(noms: list[str]) -> bool:
    """Vrai si tous les noms ont une écriture commune (même nom sans la parenthèse ni la ponctuation) ; sinon c'est peut-être
    un vrai nom de personne ou un autre artiste rattaché à tort à la même fiche : à vérifier."""
    communs = None
    for n in noms:
        v = _variantes(n)
        communs = v if communs is None else communs & v
    return bool(communs)


def chercher(emby, q: str) -> list[dict]:
    d = emby._request("GET", "/Artists", params={"Recursive": "true", "SearchTerm": q, "Limit": "30"}).json()
    return [{"id": a["Id"], "nom": a.get("Name", "")} for a in d.get("Items", [])]


def elements(emby, ids: list[str]) -> list[dict]:
    """Morceaux et clips rattachés à ces artistes (artiste ou artiste de l'album), sans doublon."""
    d = emby._request("GET", "/Items", params={"ArtistIds": ",".join(ids), "Recursive": "true", "IncludeItemTypes": "Audio,MusicVideo",
                                               "Fields": "Path,AlbumArtist,Artists", "Limit": "5000"}).json()
    d2 = emby._request("GET", "/Items", params={"AlbumArtistIds": ",".join(ids), "Recursive": "true", "IncludeItemTypes": "Audio",
                                                "Fields": "Path,AlbumArtist,Artists", "Limit": "5000"}).json()
    vus = {}
    for it in d.get("Items", []) + d2.get("Items", []):
        vus[it["Id"]] = {"id": it["Id"], "type": it["Type"], "chemin": it.get("Path", ""), "artistes": it.get("Artists") or [],
                         "artiste_album": it.get("AlbumArtist") or ""}
    return list(vus.values())


def apercu(emby, ids: list[str], noms: list[str]) -> dict:
    """Combien d'éléments portent chaque nom, et où ils sont (Musique, arrivée, clips)."""
    els = elements(emby, ids)
    compte = {n: 0 for n in noms}
    lieux = {}
    for e in els:
        for n in noms:
            if _cle(n) in {_cle(x) for x in e["artistes"] + [e["artiste_album"]]}:
                compte[n] += 1
        racine = next((r.name for r in RACINES if str(e["chemin"]).startswith(str(r) + "/")), "ailleurs")
        lieux[racine] = lieux.get(racine, 0) + 1
    return {"elements": len(els), "par_nom": compte, "lieux": lieux}


def fusionner(emby, ids: list[str], anciens_noms: list[str], nouveau: str, journal_fn=None) -> dict:
    """Réécrit les noms dans les fichiers, note les valeurs d'avant, retient les alias, demande à Emby de relire."""
    anciens = {_cle(n) for n in anciens_noms if _cle(n) != _cle(nouveau)}
    if not anciens or not nouveau.strip():
        raise ValueError("Choisis le nom à garder et au moins un autre nom.")
    d = _DOSSIER["d"]
    d.mkdir(parents=True, exist_ok=True)
    fusion_id = time.strftime("%Y%m%d-%H%M%S")
    faits, ignores, erreurs, relire = 0, 0, [], []
    with open(d / "journal.jsonl", "a", encoding="utf-8") as journal:
        for e in elements(emby, ids):
            chemin = _sur(e["chemin"])
            if not chemin:
                ignores += 1
                continue
            try:
                if e["type"] == "MusicVideo":
                    r = nfo_artiste_clip(chemin, anciens, nouveau)
                    if r:
                        nfo = chemin.with_suffix(".nfo")
                        journal.write(json.dumps({"fusion": fusion_id, "fichier": str(nfo), "nfo_avant": r[0]}, ensure_ascii=False) + "\n")
                        journal.flush()
                        nfo.write_text(r[1], encoding="utf-8")
                        faits += 1
                        relire.append(e["id"])
                    continue
                noms = lire_noms(chemin)
                nv = nouvelles_valeurs(noms, anciens, nouveau)
                if not nv:
                    continue
                journal.write(json.dumps({"fusion": fusion_id, "fichier": str(chemin), "avant": {k: noms[k] for k in nv}},
                                         ensure_ascii=False) + "\n")
                journal.flush()                              # noté AVANT d'écrire : toujours annulable
                ecrire_noms(chemin, nv)
                faits += 1
                relire.append(e["id"])
            except Exception as ex:                          # un fichier en échec n'arrête pas les autres
                erreurs.append(f"{chemin.name} : {ex}"[:200])
    alias = _lire(d / "alias.json", {})
    for a in anciens:
        alias[a] = nouveau
    alias.pop(_cle(nouveau), None)
    for k, v in list(alias.items()):                         # une ancienne fusion vers un nom maintenant fusionné suit
        if _cle(v) in anciens:
            alias[k] = nouveau
    (d / "alias.json").write_text(json.dumps(alias, ensure_ascii=False, indent=1))
    _historique(d, {"fusion": fusion_id, "nouveau": nouveau, "anciens": sorted(anciens_noms), "fichiers": faits, "quand": int(time.time())})
    for i in relire:
        try:
            emby._request("POST", f"/Items/{i}/Refresh", params={"MetadataRefreshMode": "Default", "ImageRefreshMode": "None"})
        except Exception:
            pass
    return {"fusion": fusion_id, "fichiers": faits, "ignores": ignores, "erreurs": erreurs, "relus": len(relire)}


def annuler(emby, fusion_id: str) -> dict:
    """Remet les valeurs d'avant d'une fusion (fichiers notés dans le journal) et retire ses alias."""
    d = _DOSSIER["d"]
    lignes = [json.loads(l) for l in (d / "journal.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()] \
        if (d / "journal.jsonl").exists() else []
    a_faire = [l for l in lignes if l.get("fusion") == fusion_id]
    if not a_faire:
        raise ValueError("Fusion introuvable dans le journal.")
    faits, erreurs = 0, []
    for l in reversed(a_faire):
        try:
            if "nfo_avant" in l:
                Path(l["fichier"]).write_text(l["nfo_avant"], encoding="utf-8")
            else:
                ecrire_noms(Path(l["fichier"]), l["avant"])
            faits += 1
        except Exception as ex:
            erreurs.append(f"{Path(l['fichier']).name} : {ex}"[:200])
    hist = _lire(d / "historique.json", [])
    h = next((x for x in hist if x["fusion"] == fusion_id), None)
    if h:
        alias = _lire(d / "alias.json", {})
        for a in h["anciens"]:
            if _cle(alias.get(_cle(a), "")) == _cle(h["nouveau"]):
                alias.pop(_cle(a), None)
        (d / "alias.json").write_text(json.dumps(alias, ensure_ascii=False, indent=1))
        h["annulee"] = int(time.time())
        (d / "historique.json").write_text(json.dumps(hist, ensure_ascii=False, indent=1))
    try:
        emby._request("POST", "/Library/Refresh")
    except Exception:
        pass
    return {"fichiers": faits, "erreurs": erreurs}


def alias() -> dict:
    return _lire(_DOSSIER["d"] / "alias.json", {})


def historique() -> list:
    return _lire(_DOSSIER["d"] / "historique.json", [])


def _historique(d: Path, entree: dict):
    h = _lire(d / "historique.json", [])
    h.insert(0, entree)
    (d / "historique.json").write_text(json.dumps(h[:200], ensure_ascii=False, indent=1))


def _lire(fic: Path, defaut):
    try:
        return json.loads(fic.read_text())
    except (OSError, ValueError):
        return defaut


def appliquer_alias(chemin: Path) -> bool:
    """Le rangement de Musique-arrivee : un nom fusionné auparavant est remplacé par le nom choisi. Vrai si le fichier a changé."""
    table = alias()
    if not table:
        return False
    noms = lire_noms(chemin)
    nv = {}
    for nouveau in set(table.values()):
        anciens = {k for k, v in table.items() if v == nouveau}
        courant = {**noms, **nv}
        nv.update(nouvelles_valeurs(courant, anciens, nouveau))
    if nv:
        ecrire_noms(chemin, nv)
    return bool(nv)
