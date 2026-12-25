"""Tests for the locale settings and the theme translations. Keycloak is not needed (AJA-1777).

Decision 44: with no language chosen the screen opens in English. The realm offers en and tr.
In every theme the en and tr files hold the same keys, so no text is missing in one language.
"""

import re
import unittest

from helpers import DIRECTORY, read_realm

THEME = DIRECTORY / "themes" / "identity"
# AJA-4511: the email theme lives in the Keycloakify archive source.
MESSAGE_FOLDERS = {
    "account": THEME / "account" / "messages",
    "login": THEME / "login" / "messages",
    "email": DIRECTORY / "keycloakify" / "src" / "email" / "messages",
}
PLACEHOLDER = re.compile(r"\{\{\w+\}\}|\{\d+\}")


def read_messages(path) -> dict:
    messages = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith(("#", "!")):
            continue
        key, separator, message_text = line.partition("=")
        if separator:
            messages[key.strip()] = message_text
    return messages


class DefaultLocaleTest(unittest.TestCase):
    def test_default_locale_is_english(self):
        realm = read_realm()
        self.assertEqual(realm["defaultLocale"], "en")
        self.assertEqual(set(realm["supportedLocales"]), {"en", "tr"})


class ThemeMessageKeysTest(unittest.TestCase):
    def test_en_and_tr_have_same_keys(self):
        for theme_type, folder in MESSAGE_FOLDERS.items():
            with self.subTest(theme_type):
                english = read_messages(folder / "messages_en.properties")
                turkish = read_messages(folder / "messages_tr.properties")
                self.assertEqual(sorted(set(turkish) - set(english)), [], "İngilizce dosyada eksik anahtar")
                self.assertEqual(sorted(set(english) - set(turkish)), [], "Türkçe dosyada eksik anahtar")

    def test_en_and_tr_use_same_placeholders(self):
        for theme_type, folder in MESSAGE_FOLDERS.items():
            english = read_messages(folder / "messages_en.properties")
            turkish = read_messages(folder / "messages_tr.properties")
            for key in sorted(set(english) & set(turkish)):
                with self.subTest(theme=theme_type, key=key):
                    self.assertTrue(english[key].strip(), "boş İngilizce metin")
                    self.assertEqual(set(PLACEHOLDER.findall(english[key])), set(PLACEHOLDER.findall(turkish[key])))


if __name__ == "__main__":
    unittest.main()
