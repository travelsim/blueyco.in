import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class CoinTreeReviewRuntimeTest(unittest.TestCase):
    def test_rendering_preserves_review_state_and_june_link(self):
        script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync('index.html', 'utf8');
const start = html.indexOf('function _coinFamily(');
const end = html.indexOf('let coinTreeCatalogue = null;', start);
const helperStart = html.indexOf('function canShowUnlinkedVariant(');
const helperEnd = html.indexOf('function renderCoinTree()', helperStart);
assert(start >= 0 && end > start && helperStart >= 0 && helperEnd > helperStart);
function element(tag, cls, value) {
  return {tag, cls, value, children: [], href: '', append(...nodes) {this.children.push(...nodes)}, setAttribute() {}};
}
const ctx = {el: element, document: {createTextNode: value => ({value})},
  _coinDisc: coin => element('coin', '', coin.id), coinPageUrl: coin => '/coin/' + coin.id,
  coinTreeMintageText: () => 'review', coinTreeVariantLabel: coin => coin.name,
  COINS: [{id:'set', name:'Example cover'}],
  coinTreeCatalogue: {variants:[{id:'june',display_name:'June coin'}], products:[{id:'set',coin_relationships:[{variant_id:'june',relationship:'contains',certainty:'equivalence provisional'}]}]}};
vm.createContext(ctx); vm.runInContext(html.slice(start,end) + html.slice(helperStart,helperEnd), ctx);
const byId = new Map([['june',{id:'june',name:'June coin'}], ['s1_three_coin_set',{id:'s1_three_coin_set'}]]);
const result = ctx._coinFamily({key:'bluey-1d-june',title:'Bluey $1',note:'June',coins:['june']}, byId);
const flatten = n => [n,...(n.children || []).flatMap(flatten)];
const nodes = flatten(result);
assert(nodes.some(n => n.tag === 'a' && n.value === 'Bluey $1' && n.href === '/coin/s1_three_coin_set'));
assert(nodes.some(n => typeof n.value === 'string' && n.value.includes('match under review')));
assert.equal(ctx.canShowUnlinkedVariant({identity_status:'provisional: unverified'}), false);
assert.equal(ctx.canShowUnlinkedVariant({identity_status:'catalogue-derived'}), true);
"""
        result = subprocess.run(['node', '-e', script], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
