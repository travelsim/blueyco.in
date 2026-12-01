import json, subprocess, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent

class ImpressionsTagsTest(unittest.TestCase):
    def test_tags_are_loaded_from_catalogue_for_all_impressions_products(self):
        data = json.loads((ROOT / 'bluey-coins.draft.json').read_text(encoding='utf-8'))
        products = {p['id']: p for p in data['products'] if p.get('series') == 'impressions2026'}
        expected = {
            '76604957': ['STAMP', 'SET', 'AUSPOST'],
            '76604959': ['PNC', 'AUSPOST'],
            '76604956': ['PNC', 'AUSPOST'],
            '76605600': ['PNC', 'AUSPOST'],
            '76604958': ['STAMP', 'AUSPOST'],
            '76604951': ['PNC', 'AUSPOST'],
            '76604950': ['PNC', 'AUSPOST'],
            '76604949': ['PNC', 'AUSPOST'],
        }
        self.assertEqual(set(products), set(expected))
        self.assertEqual({id: p['product_tags'] for id, p in products.items()}, expected)
        script = r'''const fs=require('fs'),vm=require('vm'); const html=fs.readFileSync('index.html','utf8'); const part=html.slice(html.indexOf('let catalogueProductTags'),html.indexOf('function toggleAttr')); const d=JSON.parse(fs.readFileSync('bluey-coins.draft.json')); const context={}; vm.runInNewContext(part+`;catalogueProductTags=new Map(${JSON.stringify(d.products.filter(p=>p.product_tags).map(p=>[p.id,p.product_tags]))});globalThis.result=coinAttributes;`,context); console.log(JSON.stringify(Object.fromEntries(d.products.filter(p=>p.series==='impressions2026').map(p=>[p.id,context.result(p)]))));'''
        actual = json.loads(subprocess.check_output(['node', '-e', script], cwd=ROOT, text=True))
        self.assertEqual(actual, expected)
        self.assertIn('catalogueProductTags = new Map(data.products', (ROOT / 'index.html').read_text(encoding='utf-8'))

    def test_every_folder_coin_has_an_individual_source_image(self):
        data = json.loads((ROOT / 'bluey-coins.draft.json').read_text(encoding='utf-8'))
        ids = {v['id'] for v in data['variants'] if v['id'].startswith(('2024-september-folder-', '2026-folder-'))}
        script = r"""const fs=require('fs'),vm=require('vm');const html=fs.readFileSync('index.html','utf8');const start=html.indexOf('const FOLDER_COIN_CROPS = ');const end=html.indexOf('\n};',start)+3;const ctx={};vm.runInNewContext(html.slice(start,end)+';globalThis.data=FOLDER_COIN_CROPS',ctx);console.log(JSON.stringify(ctx.data));"""
        crops = json.loads(subprocess.check_output(['node','-e',script],cwd=ROOT,text=True))
        self.assertEqual(set(crops), ids)
        for file, width, height, x, y, size in crops.values():
            self.assertTrue((ROOT / 'coin-images' / file).is_file())
            self.assertTrue(size > 0 and size / 2 <= x <= width - size / 2 and size / 2 <= y <= height - size / 2)

    def test_sealed_folder_may_contain_sleepytime_chase(self):
        data = json.loads((ROOT / 'bluey-coins.draft.json').read_text(encoding='utf-8'))
        sealed = next(p for p in data['products'] if p['id'] == 's3_folder')
        chase = [r for r in sealed['coin_relationships'] if r['variant_id'] == 's3_sleepytime_insert']
        self.assertEqual(len(chase), 1)
        self.assertEqual(chase[0]['relationship'], 'possibly_contains')
        self.assertIn('one in ten', chase[0]['certainty'])

if __name__ == '__main__': unittest.main()
