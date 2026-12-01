import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent

class ImpressionsTagsTest(unittest.TestCase):
    def test_numeric_product_ids_have_catalogue_tags(self):
        script = r'''const fs=require('fs'),vm=require('vm'); const html=fs.readFileSync('index.html','utf8'); const part=html.slice(html.indexOf('function coinAttributes'),html.indexOf('function toggleAttr')); const context={}; vm.runInNewContext(part+';globalThis.result=coinAttributes;',context); const ids=['76604957','76604959','76604956','76605600','76604958','76604951','76604950','76604949']; console.log(JSON.stringify(Object.fromEntries(ids.map(id=>[id,context.result({id})]))));'''
        actual = json.loads(subprocess.check_output(['node', '-e', script], cwd=ROOT, text=True))
        self.assertEqual(actual['76604957'], ['UNC','STAMP','SET','PRIVY','AUSPOST','RAM'])
        self.assertEqual(actual['76604959'], ['UNC','COLOURED','PNC','SET','AUSPOST','RAM'])
        self.assertIn('PRIVY', actual['76604956'])
        self.assertNotIn('PRIVY', actual['76605600'])
        self.assertEqual(actual['76604958'], ['PROOF','COLOURED','STAMP','SET','AUSPOST','RAM'])
        for product_id in ('76604951', '76604950'):
            self.assertEqual(actual[product_id], ['PROOF','COLOURED','PNC','AUSPOST','RAM'])
        self.assertEqual(actual['76604949'], ['UNC','COLOURED','PNC','AUSPOST','RAM'])

if __name__ == '__main__':
    unittest.main()
