import datetime as dt, importlib.util, unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("voice", Path(__file__).parents[1] / "gympilot_core" / "voice.py")
voice = importlib.util.module_from_spec(spec)
spec.loader.exec_module(voice)
DAY = dt.date(2026, 12, 20)

class VoiceTests(unittest.TestCase):
    def test_every_language_renders_every_script(self):
        for lang, month in (("hi", "दिसंबर"), ("gu", "ડિસેમ્બર"), ("en", "December")):
            for purpose in voice.PURPOSES:
                text = voice.render(voice.DEFAULTS[lang][purpose], lang, "Asha", "Fit", DAY)
                self.assertNotIn("{", text)
                self.assertIn("Asha", text)
                if purpose in ("EXPIRY", "EXPIRED"):
                    self.assertIn("20 " + month, text)

    def test_language_and_purpose_selection(self):
        self.assertEqual([voice.language(v) for v in ("gu", "en", "hi")], ["gu", "en", "hi"])
        self.assertEqual(voice.language("fr"), "hi")
        self.assertEqual(voice.template_purpose("EXP", DAY, DAY), "EXPIRY")
        self.assertEqual(voice.template_purpose("EXP", DAY, DAY + dt.timedelta(1)), "EXPIRED")
        self.assertEqual(voice.template_purpose("INACT2", DAY, DAY), "INACTIVE")

    def test_speech_token_cannot_be_moved_to_another_call(self):
        token = voice.sign("s", 5)
        self.assertEqual(voice.verify("s", token), 5)
        for bad in ("6:" + token.split(":")[1], "", "x:y", "5:ज"):
            self.assertIsNone(voice.verify("s", bad))

class WhatsAppLanguageTests(unittest.TestCase):
    def test_templates_and_localised_date(self):
        self.assertEqual(voice.wa_message("EXP", "gu", "A", "G", DAY), ("gym_renewal_reminder", ["A", "G", "20 ડિસેમ્બર"]))
        self.assertEqual(voice.wa_message("INACT2", "hi", "A", "G", DAY), ("gym_we_miss_you", ["A", "G"]))
        self.assertIsNone(voice.wa_message("WELCOME", "en", "A", "G", DAY))

if __name__ == "__main__":
    unittest.main()
