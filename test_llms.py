"""llms.txt: the AI answer-engine manifest for blueyco.in.

The file was introduced without any '$' characters (present since 934586b), so
the quick-facts block answered with no denominations or prices: "in  and
denominations", value bands as "- AUD". These tests keep the money tokens in
place, because an answer engine that quotes the file would repeat the gaps.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LLMS = (ROOT / 'llms.txt').read_text(encoding='utf-8')
LINES = LLMS.splitlines()


def section(heading):
    start = LINES.index(heading)
    body = []
    for line in LINES[start + 1:]:
        if line.startswith('#'):
            break
        body.append(line)
    return body


class LlmsManifest(unittest.TestCase):
    def test_money_tokens_survive(self):
        self.assertGreaterEqual(LLMS.count('$'), 20,
                                'llms.txt lost its $ tokens again')

    def test_no_stripped_token_shapes(self):
        # A lost "$12" leaves ':' + two spaces, or a double space before the dash.
        for number, line in enumerate(LINES, 1):
            self.assertNotRegex(line, r':\s{2,}(?:\u2013|AUD|\w)', 'line %d' % number)
            self.assertNotRegex(line, r'\s{2,}\u2013', 'line %d' % number)

    def test_legal_tender_names_both_denominations(self):
        tender = next(line for line in LINES if 'Legal Tender Status' in line)
        self.assertIn('$1', tender)
        self.assertIn('$2', tender)

    def test_circulating_coins_carry_face_values(self):
        bullets = [line for line in section('## Collector Quick Facts & Answer Engine Reference (AEO)')
                   if re.match(r'^\s{2,}- \d{4} ', line) and ('Dollarbuck' in line or 'Till Coin' in line)]
        self.assertEqual(len(bullets), 4)
        for line in bullets:
            self.assertRegex(line, r'^\s+- \d{4} \$\d ', line)

    def test_every_value_band_has_a_price_and_a_currency(self):
        bands = [line for line in section('## Collector Quick Facts & Answer Engine Reference (AEO)')
                 if re.match(r'^\s{2,}- .*AUD$', line)]
        self.assertEqual(len(bands), 6)
        for line in bands:
            self.assertRegex(line, r'\$\d[\d,]* \u2013 \$\d[\d,]* AUD$', line)


if __name__ == '__main__':
    unittest.main()
