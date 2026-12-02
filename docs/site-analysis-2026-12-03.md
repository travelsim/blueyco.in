# blueyco.in site analysis (3 Dec 2026)

Source: `index.html` product data (`COINS`, `collectionVariants`, `collectionNote`) and `bluey-coins.draft.json` on `main` at 5550bff.

## The 9 provisional variants

| Variant id | Site product text | Identity from site text | Verdict |
|---|---|---|---|
| `2024-september-folder-heelers` | `s1_impressions_2coin_privy_minisheet_heelers` ("The Heelers") | Design named in collection | Name matches site; coin face not stated per design |
| `2024-september-folder-grannies` | `s1_impressions_2coin_privy_minisheet_grannies` ("The Grannies") | Design named in collection | Name matches site |
| `2024-september-folder-muffinsocks` | `..._muffinsocks` ("Muffin & Socks") | Design named in collection | Name matches site |
| `2024-september-folder-stripes` | `..._stripes` ("Uncle Stripe, Aunt Trixie & Nana") | Design named in collection | Name matches site |
| `2024-september-folder-radfrisky` | `..._radfrisky` ("Uncle Rad & Frisky") | Design named in collection | Name matches site |
| `2024-september-folder-blueyfriends` | `..._blueyfriends` ("Bluey & Friends") | Design named in collection | Name matches site |
| `2024-september-folder-blueybingofriends` | `..._blueybingofriends` ("Bluey, Bingo & Friends") | Design named in collection | Name matches site |
| `2024-september-folder-mumdad` | `..._mumdad` ("Mum & Dad") | Design named in collection | Name matches site; draft name says "Chilli & Bandit" |
| `2024-september-coloured-bluey` | `s1_impressions_pnc_colour`, `s1_coloured_insert_variant` | RAM 2024 $1 AlBr coloured uncirculated coin | Site text supports it |

Caveats:
- The folder product (`s1_10_coin_folder_set` / `_opened`) describes tube states only (sealed mystery, opened base set, complete with hit). It does not name the 8 unmarked coins.
- The minisheet collections name the designs but say only "the design's 2024 $1 uncirculated coin and $1 privy mark uncirculated coin (unlimited mintage)". They give no per-design mintage.
- `mumdad` naming differs: draft says "Chilli & Bandit", site collection says "Mum & Dad". Needs a decision before changing the draft.
- Coloured Bluey mintage: site gives 5,000 struck for the PNC (product 11450), and a derived 15,750 for the tube hit (1-in-10 of 157,500). Not changed in the draft here.

## Not changed in this branch

No edits to `bluey-coins.draft.json` or `index.html`. The draft's `identity_status` and `coin_mintage` need the decisions above before they change.
