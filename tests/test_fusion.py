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
        self.assertEqual(fusion.lire_noms(self.m4a), {"\xa9ART": ["(G)I-DLE"], "aART": ["(G)I-DLE"]})
        self.assertEqual(fusion.lire_noms(self.mp3)["TPE2"], ["(G)I-DLE"])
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
        self.assertTrue(fusion.appliquer_alias(self.m4a))
        self.assertEqual(fusion.lire_noms(self.m4a)["\xa9ART"], ["(G)I-DLE"])


if __name__ == "__main__":
    unittest.main()
