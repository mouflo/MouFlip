"""Fusion d'artistes : noms entiers seulement, valeurs d'avant notées, annulable, alias suivis par le rangement."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import fusion


def _son(chemin: Path):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.2", str(chemin)], check=True)


class RemplacerTest(unittest.TestCase):
    def test_noms_entiers(self):
        anciens = {fusion._cle("i-dle"), fusion._cle("(G)I-DLE (여자)아이들")}
        self.assertEqual(fusion.remplacer("i-dle", anciens, "(G)I-DLE"), "(G)I-DLE")
        self.assertEqual(fusion.remplacer("I-DLE", anciens, "(G)I-DLE"), "(G)I-DLE")
        self.assertEqual(fusion.remplacer("i-dle feat. Soyeon", anciens, "(G)I-DLE"), "(G)I-DLE feat. Soyeon")
        self.assertEqual(fusion.remplacer("i-dle girls", anciens, "(G)I-DLE"), "i-dle girls")
        self.assertEqual(fusion.remplacer("(G)I-DLE (여자)아이들", anciens, "(G)I-DLE"), "(G)I-DLE")


class FusionFichiersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = Path(self.tmp.name)
        self.mus = r / "Musique" / "(G)I-DLE (여자)아이들"
        self.clips = r / "Video clip" / "(G)I-DLE"
        self.mus.mkdir(parents=True); self.clips.mkdir(parents=True)
        self.m4a, self.mp3 = self.mus / "a.m4a", self.mus / "b.mp3"
        _son(self.m4a); _son(self.mp3)
        from mutagen.easyid3 import EasyID3
        from mutagen.mp4 import MP4
        t = MP4(self.m4a); t["\xa9ART"] = ["i-dle"]; t["aART"] = ["(G)I-DLE (여자)아이들"]; t.save()
        e = EasyID3(); e["artist"] = "(G)I-DLE"; e["albumartist"] = "(G)I-DLE (여자)아이들"; e.save(self.mp3)
        self.clip = self.clips / "c.mkv"; self.clip.write_bytes(b"x")
        self.clip.with_suffix(".nfo").write_text("<musicvideo><artist>i-dle</artist></musicvideo>", encoding="utf-8")
        fusion.configurer(r / "data" / "fusions")
        self.p = mock.patch.object(fusion, "RACINES", (r / "Musique", r / "Video clip"))
        self.p.start()
        self.els = [{"id": "1", "type": "Audio", "chemin": str(self.m4a), "artistes": [], "artiste_album": ""},
                    {"id": "2", "type": "Audio", "chemin": str(self.mp3), "artistes": [], "artiste_album": ""},
                    {"id": "3", "type": "MusicVideo", "chemin": str(self.clip), "artistes": [], "artiste_album": ""},
                    {"id": "4", "type": "Audio", "chemin": "/etc/passwd", "artistes": [], "artiste_album": ""}]

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_fusion_puis_annulation(self):
        emby = mock.Mock()
        with mock.patch.object(fusion, "elements", return_value=self.els):
            r = fusion.fusionner(emby, ["a", "b", "c"], ["i-dle", "(G)I-DLE (여자)아이들", "(G)I-DLE"], "(G)I-DLE")
        self.assertEqual(r["fichiers"], 3)
        self.assertEqual(r["ignores"], 1)                                   # hors des dossiers de musique : jamais touché
        neuf = self.mus.parent / "(G)I-DLE"                                 # le dossier a pris le nom gardé
        self.assertFalse(self.mus.exists())
        self.assertEqual(fusion.lire_noms(neuf / "a.m4a"), {"\xa9ART": ["(G)I-DLE"], "aART": ["(G)I-DLE"]})
        self.assertEqual(fusion.lire_noms(neuf / "b.mp3")["TPE2"], ["(G)I-DLE"])
        self.assertIn("<artist>(G)I-DLE</artist>", self.clip.with_suffix(".nfo").read_text(encoding="utf-8"))
        self.assertEqual(fusion.alias()["i-dle"], "(G)I-DLE")
        fusion.annuler(emby, r["fusion"])
        self.assertEqual(fusion.lire_noms(self.m4a), {"\xa9ART": ["i-dle"], "aART": ["(G)I-DLE (여자)아이들"]})
        self.assertIn("<artist>i-dle</artist>", self.clip.with_suffix(".nfo").read_text(encoding="utf-8"))
        self.assertEqual(fusion.alias(), {})

    def test_alias_applique_au_rangement(self):
        emby = mock.Mock()
        with mock.patch.object(fusion, "elements", return_value=[]):
            fusion.fusionner(emby, ["a", "b"], ["i-dle", "(G)I-DLE"], "(G)I-DLE")
        m4a = self.mus.parent / "(G)I-DLE" / "a.m4a"
        self.assertTrue(fusion.appliquer_alias(m4a))
        self.assertEqual(fusion.lire_noms(m4a)["\xa9ART"], ["(G)I-DLE"])


if __name__ == "__main__":
    unittest.main()


class DossiersTest(unittest.TestCase):
    def test_renommer_reunir_et_annuler(self):
        with tempfile.TemporaryDirectory() as t:
            r = Path(t); mus = r / "Musique"
            (mus / "Sunmi (선미)" / "WARNING").mkdir(parents=True)
            (mus / "Sunmi" / "Noir").mkdir(parents=True)
            (mus / "Sunmi (선미)" / "WARNING" / "Sunmi (선미) - WARNING - 01 - Siren.mp3").write_bytes(b"a")
            (mus / "Sunmi (선미)" / "artist.nfo").write_text("ancienne")
            (mus / "Sunmi" / "artist.nfo").write_text("gardee")
            (mus / "IU" / "x").mkdir(parents=True)
            fusion.configurer(r / "data" / "fusions")
            (r / "data" / "fusions").mkdir(parents=True)
            emby = mock.Mock()
            with mock.patch.object(fusion, "RACINES", (mus,)):
                res = fusion.renommer_et_noter(emby, "Sunmi", "f1")
                fusion._historique(r / "data" / "fusions", {"fusion": "f1", "nouveau": "Sunmi", "anciens": [], "fichiers": 0, "quand": 0})
            self.assertFalse((mus / "Sunmi (선미)").exists())
            self.assertTrue((mus / "Sunmi" / "WARNING" / "Sunmi - WARNING - 01 - Siren.mp3").exists())
            self.assertEqual((mus / "Sunmi" / "artist.nfo").read_text(), "gardee")
            self.assertTrue((mus / "IU" / "x").exists())
            self.assertEqual(res["conflits"], [])
            fusion.annuler(emby, "f1")
            self.assertTrue((mus / "Sunmi (선미)" / "WARNING" / "Sunmi (선미) - WARNING - 01 - Siren.mp3").exists())
            self.assertFalse((mus / "Sunmi" / "WARNING").exists())


class RestesTest(unittest.TestCase):
    def test_dossier_recree_par_emby_retire(self):
        with tempfile.TemporaryDirectory() as t:
            r = Path(t); mus = r / "Musique"
            (mus / "Sunmi").mkdir(parents=True)
            (mus / "Sunmi (선미)").mkdir()
            (mus / "Sunmi (선미)" / "artist.nfo").write_text("x")
            (mus / "Sunmi (선미)" / "folder.jpg").write_bytes(b"x")
            (mus / "TWICE (트와이스)" / "Album").mkdir(parents=True)          # vraie musique : jamais touché
            (mus / "TWICE").mkdir()
            (mus / "Seul (솔로)").mkdir()                                    # pas de dossier latin : jamais touché
            (mus / "Seul (솔로)" / "artist.nfo").write_text("x")
            fusion.configurer(r / "data" / "fusions")
            retires = fusion.nettoyer_restes((mus,))
            self.assertEqual([Path(x).name for x in retires], ["Sunmi (선미)"])
            self.assertTrue((mus / "TWICE (트와이스)" / "Album").exists())
            self.assertTrue((mus / "Seul (솔로)").exists())
            self.assertTrue(list((r / "data" / "sauvegardes").rglob("artist.nfo")))
