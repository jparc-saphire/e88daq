"""A syntax slip in the script of the controller page stops all of it (the page stays at 'Data saving: checking...').
There is no JavaScript engine in the test environment, so this checks the slip that happened: an unquoted object key with a hyphen."""
import pathlib
import re
import unittest

PAGE = pathlib.Path(__file__).resolve().parents[1] / 'nestdaq/webctl/daq-webctl.html'


def strip_strings(text):
    return re.sub(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`(?:[^`\\]|\\.)*`", "''", text)


class ControllerPage(unittest.TestCase):
    def test_object_literal_keys_are_valid(self):
        text = PAGE.read_text(encoding='utf-8')
        checked = 0
        for line in text.splitlines():
            m = re.match(r'\s*(?:const|let|var)\s+(\w+)\s*=\s*\{(.*)\};?\s*$', line)
            if not m:
                continue
            body = strip_strings(m.group(2))
            for key in re.findall(r'(?:^|,)\s*([^\s,:]+)\s*:', body):
                checked += 1
                self.assertRegex(key, r'^(?:[A-Za-z_$][\w$]*|\'\')$', f'{m.group(1)}: bad object key {key!r}')
        self.assertGreater(checked, 0)

    def test_filter_names_cover_every_kind_of_the_page(self):
        text = PAGE.read_text(encoding='utf-8')
        names = re.search(r'const FILTER_NAMES = \{(.*?)\};', text).group(1)
        for kind in re.findall(r'<option value="([\w-]+)"', text[text.index('id="filter-kind"'):][:900]):
            self.assertIn(f"'{kind}'", names, kind)


    def test_end_process_goes_to_session_page_after_the_session_ended(self):
        text = PAGE.read_text(encoding='utf-8')
        self.assertIn("if (cmd === 'END') endPressed = true;", text)
        self.assertIn("if (endPressed && j && !j.session_running) location.href = 'session/';", text)


if __name__ == '__main__':
    unittest.main()
