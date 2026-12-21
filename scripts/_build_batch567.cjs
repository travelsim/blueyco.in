// One-off generator for sold-listings batch5/6/7 (30/29/28 Nov 2026 pasted sales).
// Produces a single SQL transaction file mirroring the batch3/batch4 convention
// already live in Melbourne: new placeholder products first, then one listings
// row + one sale_import_evidence row per in-scope record. Held/ambiguous rows
// get only a sale_import_evidence row with product_id NULL. Out-of-window and
// off-catalog rows are not written at all (reported separately).
const crypto = require('crypto');
const fs = require('fs');

function hash(str, len) {
  return crypto.createHash('sha256').update(str).digest('hex').slice(0, len);
}
function esc(s) {
  if (s === null || s === undefined) return 'NULL';
  return "'" + String(s).replace(/'/g, "''") + "'";
}
function escJson(obj) {
  return "'" + JSON.stringify(obj).replace(/'/g, "''") + "'::jsonb";
}

const NEW_PRODUCTS = [
  ['batch5-lot-pair-uncoloured-01', '2024 $1 Bluey and Bingo uncoloured UNC pair (2 coins)'],
  ['batch5-mixed-series-lot-01', 'Mixed commemorative series bulk lot including Bluey (not a single product)'],
  ['batch6-privy-set5-01', '2026 $2 Bluey full privy-mark 5-card set (no till coins)'],
  ['batch6-bulk-till-02', '2026 $2 Bluey/Bingo till coin bulk bags or rolls (many coins)'],
  ['batch6-lot-pair-dollarbuck-01', '2024 $1 Bluey and Bingo coloured Dollarbuck pair (2 coins)'],
];

// batch, dateSold, rows[]
// row: {title, price, delivery, basis, bids, productId, status, medianEligible, note, held, holdReason}
const BATCHES = [
  { n: 5, date: '2026-11-30', rows: [
    { title: '2024 $1 One Dollar BLUEY 10-Coin Set In Folder', price: 117.30, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 's1_10_coin_folder_set', status: 'confirmed_sold', medianEligible: false, note: 'Best Offer: displayed price not treated as paid value.' },
    { title: '2025 BLUEY$2.00 IN CHRISTMAS CARD', price: 35.00, delivery: 0, basis: 'Auction (2 bids)', held: true, holdReason: 'No catalogue product is a $2 Christmas coin (catalogue only has $1 Christmas: s2_xmas_unc/s2_xmas_silv); possible seller denomination typo, held pending.' },
    { title: '2026 Bluey $1 and $2 Limited-Edition 2-Coin Postal Numismatic Cover', price: 233.27, delivery: 8.26, basis: 'Buy It Now', productId: '76604956', status: 'confirmed_sold', medianEligible: true },
    { title: 'Bluey Cricket 2026 Australia $1 One Dollar Buck Blue Coloured Coin 2027', price: 25.00, delivery: 0, basis: 'Buy It Now', productId: 's4_cricket_unc', status: 'confirmed_sold', medianEligible: true },
    { title: '2024 Bluey and Bingo $1 Dollar buck UNC uncolored 2 coins in 2x2 Holder', price: 11.10, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 'batch5-lot-pair-uncoloured-01', status: 'excluded', medianEligible: false, note: 'Uncoloured Bluey+Bingo pair, not the standard coloured till pair; Best Offer.' },
    { title: '2025 $1 Bluey Christmas Coloured Uncirculated Coin', price: 37.80, delivery: 6.63, basis: 'Best Offer (accepted price unknown)', productId: 's2_xmas_unc', status: 'confirmed_sold', medianEligible: false },
    { title: '2026 $2 Bluey & Bingo Coloured Coins - Uncirculated 2 Coins in 2x2s', price: 11.95, delivery: 0, basis: 'Buy It Now', productId: 'batch3-lot-pair-08', status: 'excluded', medianEligible: false, note: 'Generic coloured pair, not till-design wording.' },
    { title: '2026 Bluey $2 Coin Set 7 Coins - 5 Coin Collection + 2 Coloured Till Coins', price: 45.85, delivery: 0, basis: 'Buy It Now', productId: 'batch3-set-7coin-14', status: 'excluded', medianEligible: false },
    { title: '2025 BLUEY & BINGO HANGING CHRISTMAS COLOUR $1 DOLLAR BUCK UNCIRCULATED COIN', price: 29.32, delivery: 0, basis: 'Buy It Now', held: true, holdReason: 'Names both characters on a Christmas "hanging" decoration coin; unclear if single coin or 2-coin pair, and "hanging" ornament variant is not in the catalogue text. Held pending.' },
    { title: '2026 $2 Bluey Sleepytime Impressions PNC. 328/3500', price: 89.00, delivery: 5.00, basis: 'Buy It Now', productId: '76604949', status: 'confirmed_sold', medianEligible: true },
    { title: '20 x Australian $1 Coins - Collectable Commemoratives, Bluey, Matildas and more', price: 53.65, delivery: 13.44, basis: 'Best Offer (accepted price unknown)', productId: 'batch5-mixed-series-lot-01', status: 'excluded', medianEligible: false, note: 'Mixed commemorative series bulk lot; Bluey content unquantifiable.' },
    { title: '2026 $2 BLUEY Coin - Camping - Uncirculated - comes in 2x2', price: 7.99, delivery: 0, basis: 'Buy It Now', productId: 's3_camping', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 $2 BLUEY Coin - Granny Mobile - Uncirculated - comes in 2x2', price: 9.95, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 's3_granny', status: 'confirmed_sold', medianEligible: false },
    { title: '2026 $2 BLUEY Coin - BABY RACE - Uncirculated - comes in 2x2', price: 9.95, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 's3_babyrace', status: 'confirmed_sold', medianEligible: false },
    { title: '2026 $2 BLUEY Coin - Rain - Uncirculated - comes in 2x2', price: 9.95, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 's3_rain', status: 'confirmed_sold', medianEligible: false },
    { title: '2026 $2 Bluey & Bingo Coloured Coins Set Till Design 2x Coins', price: 9.50, delivery: 0, basis: 'Buy It Now', productId: 'batch3-lot-pair-09', status: 'excluded', medianEligible: false },
    { title: '2025 $1 Coloured Uncirculated Coin - Bluey Christmas Dollar Bucks Al/ Bronze', price: 37.78, delivery: 10.00, basis: 'Best Offer (accepted price unknown)', productId: 's2_xmas_unc', status: 'confirmed_sold', medianEligible: false },
  ]},
  { n: 6, date: '2026-11-29', rows: [
    { title: '2026 Bluey FULL set $2 5-Coin Tube + 2*$2 Colour Till coin= 7 + Official Folder', price: 53.50, delivery: 0, basis: 'Buy It Now', productId: 'batch3-set-7coin-15', status: 'excluded', medianEligible: false },
    { title: 'Bluey: The Heelers Silver Proof Limited Edition (PNC) /700 CONFIRMED PRESALE', price: 230.00, delivery: 0, basis: 'Buy It Now (presale, coupon-adjusted price also offered)', held: true, holdReason: 'Presale reservation sale with a coupon-discounted alternative price quoted alongside the listed price; final paid amount uncertain. Held pending.' },
    { title: '2026 $2 BLUEY Coin Sleepy Time - Uncirculated - comes in 2x2', price: 16.95, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 's3_sleepytime', status: 'confirmed_sold', medianEligible: false },
    { title: '2026 Bluey $2 Uncirculated Collection Folder and 5-Coin Set - On-hand', price: 45.99, delivery: 0, basis: 'Buy It Now', productId: 's3_folder', status: 'confirmed_sold', medianEligible: true },
    { title: 'Australia 2027 $1 Bluey Cricket 1 Dollar Coloured Silver Proof Coin', price: 123.65, delivery: 13.00, basis: 'Auction (15 bids)', productId: 's4_cricket_proof', status: 'confirmed_sold', medianEligible: true },
    { title: 'RARE BLUEY 2024 $1.00 DOLLAR BLUEY DOLLAR BUCK COIN', price: 4.99, delivery: 0, basis: 'Buy It Now', productId: 's1_bluey', status: 'confirmed_sold', medianEligible: true },
    { title: '2025 BLUEY CHRISTMAS DOLLARBUCK $1 COLOURED UNCIRCULATED COIN DECORATION RAM', price: 20.00, delivery: 11.95, basis: 'Auction (1 bid)', productId: 's2_xmas_unc', status: 'confirmed_sold', medianEligible: true },
    { title: '2024 $1 Bluey & Bingo Dollarbucks Premium Coin Roll Set by ACS One Dollar', price: 100.00, delivery: 12.50, basis: 'Auction (1 bid)', skip: true, skipReason: 'Third-party (ACS) aftermarket coin roll, not a RAM catalogue product.' },
    { title: 'Bluey: Bingo $1 and $2 Limited-Edition 2-Coin Postal Numismatic Cover (PNC)', price: 209.99, delivery: 6.63, basis: 'Best Offer (accepted price unknown)', productId: '76605600', status: 'confirmed_sold', medianEligible: false },
    { title: 'Bluey For Real Life 2026 Two Dollar Bucks Coin Bingo Blue $2 Color Australia UNC', price: 5.43, delivery: 0, basis: 'Buy It Now', productId: 's3_till_bluey', status: 'confirmed_sold', medianEligible: true, note: 'Episode-title wording but description is a standalone circulated coin, not a PNC.' },
    { title: '2026 $2 Two Dollar Bluey - Bingo Hooray Coin - Circulated - Comes in a 2x2 #3', price: 4.99, delivery: 0, basis: 'Buy It Now', productId: 's3_till_bingo', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 $2 Bluey & Bingo PNC $2 Coin Set Limited Issue', price: 42.06, delivery: 12.00, basis: 'Auction (15 bids)', held: true, holdReason: 'Names both characters for a "$2 Coin Set" PNC; unclear whether this is s3_pnc_bluey, s3_pnc_bingo, or a bundle of both. Held pending.' },
    { title: 'Bluey Buck $50 Dollar 24k Gold Foil Novelty Banknote Set Of 5 Notes. Bluey Bingo', price: 29.95, delivery: 5.70, basis: 'Buy It Now', skip: true, skipReason: 'Novelty gold-foil banknote set, not a RAM coin; also sold 16 Nov (outside this batch window).' },
    { title: '4x 2026 BLUEY Sleepy Time $2 Coin. AUSTRALIAN Two Dollar Non-Colour Coin', price: 50.00, delivery: 5.90, basis: 'Buy It Now', productId: 's3_sleepytime', status: 'confirmed_sold', medianEligible: false, note: '4-coin lot sold for $50 total; per-unit price not asserted.' },
    { title: '2027 $1 Coloured Silver Proof Bluey Cricket Coin RAM COA #614 NEW', price: 110.65, delivery: 15.00, basis: 'Auction (11 bids)', productId: 's4_cricket_proof', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 $2 Bluey & Bingo Coloured Coins Set Till Design 2x Coins', price: 12.95, delivery: 0, basis: 'Buy It Now', productId: 'batch3-lot-pair-09', status: 'excluded', medianEligible: false },
    { title: '2026 $2 Bluey & Bingo Coloured AUNC Coins Set Till Design 2x Coins In Capsule', price: 12.99, delivery: 3.99, basis: 'Buy It Now', productId: 'batch3-lot-pair-09', status: 'excluded', medianEligible: false },
    { title: '2026 $2 - Bluey - Coloured Proof Coin - UNOPENED - Royal Australian Mint', price: 142.50, delivery: 15.73, basis: 'Auction (14 bids)', productId: 'batch3-ambig-33', status: 'excluded', medianEligible: false, note: 'Coloured proof, alloy (AlBr vs silver) not stated.' },
    { title: '2026 Australia Full Set of Bluey Privy Mark UNC $2 Coin in Card Set of 5', price: 57.06, delivery: 12.00, basis: 'Auction (12 bids)', productId: 'batch6-privy-set5-01', status: 'excluded', medianEligible: false },
    { title: '2027 $1 - Coloured Silver Proof Coin - UNOPENED - Bluey Cricket - RAM', price: 126.55, delivery: 15.73, basis: 'Auction (27 bids)', productId: 's4_cricket_proof', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 $2 Two Dollar Bluey - Bingo Hooray Coin - Circulated - Comes in a 2x2 #10', price: 4.99, delivery: 0, basis: 'Buy It Now', productId: 's3_till_bingo', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 $2 Bluey Silver Coloured Proof Coin PCGS Graded PR70DCAM', price: 323.00, delivery: 12.00, basis: 'Auction (15 bids)', productId: 's3_proof_silv', status: 'confirmed_sold', medianEligible: false, note: 'PCGS-graded; price reflects grading premium over raw product value.' },
    { title: '2026 $2 Bluey ALBr Coloured Proof Coin PCGS Graded PR70DCAM (a)', price: 169.16, delivery: 12.00, basis: 'Auction (16 bids)', productId: 's3_proof_ab', status: 'confirmed_sold', medianEligible: false, note: 'PCGS-graded; price reflects grading premium over raw product value.' },
    { title: '2026 $2 Bluey ALBr Coloured Proof Coin PCGS Graded PR70DCAM (b)', price: 192.50, delivery: 12.00, basis: 'Auction (15 bids)', productId: 's3_proof_ab', status: 'confirmed_sold', medianEligible: false, note: 'PCGS-graded; price reflects grading premium over raw product value.' },
    { title: '2027 BLUEY CRICKET $1 COLOURED UNC COIN ON CARD.', price: 21.90, delivery: 4.00, basis: 'Auction (1 bid)', productId: 's4_cricket_unc', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 $2 Bluey & Bingo Coloured UNCIRCULATED Coins Set Till Design 2x Coins.', price: 13.79, delivery: 0, basis: 'Buy It Now', productId: 'batch3-lot-pair-09', status: 'excluded', medianEligible: false },
    { title: '2026 $2 Bluey & Bingo Coloured UNC Coins Set Till Design 2x25 Coins in RAM bags', price: 144.00, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 'batch6-bulk-till-02', status: 'excluded', medianEligible: false },
    { title: '2024 Bluey $1 Dollar Buck Coin lightly circulated in 2x2 flip', price: 1.90, delivery: 1.80, basis: 'Buy It Now', productId: 's1_bluey', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 Australia Bluey Sleepytime Two Dollar $2 Coin Bingo Blue Uncirculated', price: 15.00, delivery: 0, basis: 'Buy It Now', productId: 's3_sleepytime', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 Bluey $2 AlBr Coloured Proof Coin RAM', price: 170.00, delivery: 15.19, basis: 'Best Offer (accepted price unknown)', productId: 's3_proof_ab', status: 'confirmed_sold', medianEligible: false },
    { title: '2026 $2 Two Dollar Bluey - Bingo Hooray Coin - Circulated - Comes in a 2x2 #1', price: 4.99, delivery: 0, basis: 'Buy It Now', productId: 's3_till_bingo', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 $2 Bluey & Bingo Coloured Set Till Coins 2x Coins Uncirculated', price: 10.00, delivery: 2.00, basis: 'Best Offer (accepted price unknown)', productId: 'batch3-lot-pair-09', status: 'excluded', medianEligible: false },
    { title: 'Bluey Buck 2024 $1 Coin Dollar buck $1 Australia aUNC', price: 4.21, delivery: 2.50, basis: 'Buy It Now', productId: 's1_bluey', status: 'confirmed_sold', medianEligible: true },
    { title: 'Bluey 2026 $2 Coin & Minisheet Collection Boxed Set of 5 IN HAND EXPRESS SHIP', price: 349.99, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: '76604957', status: 'confirmed_sold', medianEligible: false },
    { title: 'Bluey 2026 $2 5-Coin Set + 2 Coloured Coins from Till in folder ready to ship', price: 37.80, delivery: 0, basis: 'Buy It Now', productId: 'batch3-set-7coin-15', status: 'excluded', medianEligible: false },
    { title: 'Australia 2027 $1 Bluey Cricket. Coloured Uncirculated Coin.', price: 24.99, delivery: 7.49, basis: 'Buy It Now', productId: 's4_cricket_unc', status: 'confirmed_sold', medianEligible: true },
    { title: '2024 Bluey $1 Dollar Bucks Coin Collection - Bluey', price: 4.99, delivery: 0, basis: 'Buy It Now', productId: 's1_bluey', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 $2 Bluey & Bingo Coloured Till Coin Pair (2 x $2 coins)', price: 7.50, delivery: 3.00, basis: 'Buy It Now', productId: 'batch3-lot-pair-09', status: 'excluded', medianEligible: false },
    { title: '2026 Bluey & Bingo Colour Dollarbucks Pair COMPLETE Your Folder Royal Australian', price: 49.62, delivery: 21.86, basis: 'Best Offer (accepted price unknown)', productId: 'batch6-lot-pair-dollarbuck-01', status: 'excluded', medianEligible: false, note: 'US seller; $1-series Dollarbuck pair, not the $2 series.' },
    { title: '2026 Australia UNC Bingo Bluey RAM $2 Two Dollar Colour Coin Pair 2 Bank Rolls', price: 248.00, delivery: 10.95, basis: 'Best Offer (accepted price unknown)', productId: 'batch6-bulk-till-02', status: 'excluded', medianEligible: false },
    { title: 'Bluey Cricket Proof Coin Australian mint', price: 32.50, delivery: 8.26, basis: 'Best Offer (accepted price unknown)', productId: 's4_cricket_proof', status: 'confirmed_sold', medianEligible: false },
    { title: '2026 Bluey Coin $2 UNC Folder and 5 Coin in Sealed Tube Free Tracked Post', price: 71.00, delivery: 0, basis: 'Best Offer (accepted price unknown)', skip: true, skipReason: 'Sold 6 May 2026 - outside the 28-30 Nov batch window; verify separately against existing coverage.' },
    { title: '2026 $2 Bluey 5 Coin Set Sealed + 2 Colour Till Coins + Folder Total 7 Coins', price: 50.00, delivery: 9.60, basis: 'Buy It Now', productId: 'batch3-set-7coin-15', status: 'excluded', medianEligible: false },
    { title: '2025 Australian Bluey Christmas $1 Coloured Uncirculated Coin In Card Xmas', price: 42.95, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 's2_xmas_unc', status: 'confirmed_sold', medianEligible: false, note: 'Sold 24 Nov 2026; distinct from the batch4 24-Nov row (different price/title), not a duplicate.', dateOverride: '2026-11-24' },
    { title: 'New: 2026 $2 Bluey & Bingo Coloured Coins Set 2x25 Coins In Original Mint Bags', price: 150.00, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 'batch6-bulk-till-02', status: 'excluded', medianEligible: false },
  ]},
  { n: 7, date: '2026-11-28', rows: [
    { title: 'UNC 2026 Bluey Bingo Set of 2 Coloured Coins Bucks Two Dollar Blue $2 ex bag', price: 15.99, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 'batch3-lot-pair-08', status: 'excluded', medianEligible: false },
    { title: "2024 Australian $1 Bluey 'Dollarbuck' - Bingo - Cotton & Co Coin Roll", price: 46.00, delivery: 12.00, basis: 'Auction (8 bids)', skip: true, skipReason: 'Third-party (Cotton & Co) aftermarket coin roll, not a RAM catalogue product.' },
    { title: 'Bluey Coloured Sleepytime Two Dollar Coin Australia Kids Gift Rare Blue $2 - New', price: 118.95, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 's3_sleepytime', status: 'confirmed_sold', medianEligible: false },
    { title: '2026 $2 BLUEY Coin - Baby Race - Uncirculated - comes in 2x2', price: 7.99, delivery: 0, basis: 'Buy It Now', productId: 's3_babyrace', status: 'confirmed_sold', medianEligible: true },
    { title: 'UNC 2026 $2 BLUEY COLOURED TILL COIN (BINGO & BLUEY) Free Tracked Postage.', price: 10.88, delivery: 0, basis: 'Buy It Now', productId: 'batch3-ambig-34', status: 'excluded', medianEligible: false, note: 'Singular "till coin" wording but character ambiguous between Bluey/Bingo.' },
    { title: 'Mix Lot VEGEMITES & Baby Proof Sets. 2 Cmints $1 Bluey And Lots More 99c start', price: 356.00, delivery: 16.39, basis: 'Auction (33 bids)', productId: 'batch5-mixed-series-lot-01', status: 'excluded', medianEligible: false },
    { title: '2024 BLUEY 10 COIN FOLDER, COMPLETE SET IN PLACE', price: 102.00, delivery: 10.00, basis: 'Buy It Now', productId: 's1_10_coin_folder_set', status: 'confirmed_sold', medianEligible: true },
    { title: '2027 $1 Bluey Cricket Coloured Uncirculated Coin', price: 24.99, delivery: 0, basis: 'Buy It Now', productId: 's4_cricket_unc', status: 'confirmed_sold', medianEligible: true },
    { title: 'Bingo $2 2026 Orange Two Dollar Bucks - Hooray Bluey Till Coin $2 Coloured Coin.', price: 7.25, delivery: 1.90, basis: 'Best Offer (accepted price unknown)', productId: 's3_till_bingo', status: 'confirmed_sold', medianEligible: false },
    { title: 'our animals our country silver proof, bluey folder, acdc coin, queen centenary', price: 324.30, delivery: 20.00, basis: 'Auction (2 bids)', productId: 'batch5-mixed-series-lot-01', status: 'excluded', medianEligible: false },
    { title: 'Bluey Bingo Set of 2 Colored Coins Bucks 2026 Two Dollar Blue $2 Dog Australian', price: 27.29, delivery: 31.24, basis: 'Best Offer (accepted price unknown)', productId: 'batch3-lot-pair-08', status: 'excluded', medianEligible: false },
    { title: '2x UNC 2026 Bluey Bingo Set of 2 Coloured Coins Bucks Two Dollar Blue $2 ex bag', price: 30.99, delivery: 0, basis: 'Best Offer (accepted price unknown)', productId: 'batch6-bulk-till-02', status: 'excluded', medianEligible: false, note: 'Two pairs (4 coins) bulk, not a single pair.' },
    { title: '2026 $2 BLUEY SET 7 COINS IN FOLDER inc 2 COLOURED TILL COINS .', price: 30.38, delivery: 9.60, basis: 'Auction (1 bid)', productId: 'batch3-set-7coin-15', status: 'excluded', medianEligible: false },
    { title: '2024 $1 Bingo Carded Coin Bluey UNC Privy Mark', price: 27.20, delivery: 10.60, basis: 'Best Offer (accepted price unknown)', skip: true, skipReason: 'Sold 21 Sep 2026 - outside the 28-30 Nov batch window; verify separately against existing coverage.' },
    { title: 'Australia 2025 $1 Bluey Christmas Colourised Al-Br Coin PCGS MS68', price: 106.70, delivery: 8.26, basis: 'Auction (1 bid)', productId: 's2_xmas_unc', status: 'confirmed_sold', medianEligible: false, note: 'PCGS-graded; price reflects grading premium.' },
    { title: 'Australia 2024 $1 Bluey The Grannies Dollarbucks Colourised Coin PCGS MS69', price: 106.70, delivery: 8.26, basis: 'Auction (2 bids)', productId: 's1_coloured_grannies', status: 'confirmed_sold', medianEligible: false, note: 'PCGS-graded; price reflects grading premium.' },
    { title: '2024 RAM Bluey Dollarbucks $1 Uncirculated Ten Coin Set in tube with folder', price: 88.99, delivery: 9.60, basis: 'Buy It Now', productId: 's1_10_coin_folder_set', status: 'confirmed_sold', medianEligible: true },
    { title: 'BLUEY 2026 AUSTRALIAN FULL SET 0F 5 PLUS 2 X $2.00 COLOUR CHANGE COINS = 7', price: 59.90, delivery: 15.90, basis: 'Best Offer (accepted price unknown)', productId: 'batch3-set-7coin-14', status: 'excluded', medianEligible: false },
    { title: '10 x 2026 Bluey FULL set $2 5-Coin Tube Sealed Unopened New', price: 445.00, delivery: 0, basis: 'Buy It Now', productId: 'batch3-bulk-27', status: 'excluded', medianEligible: false },
    { title: '2026 BLUEY $2 DOLLAR COLOURED SILVER PROOF STRUCK COIN MINT UNC', price: 199.00, delivery: 11.95, basis: 'Buy It Now', productId: 's3_proof_silv', status: 'confirmed_sold', medianEligible: true },
    { title: 'Australia 2026 Bluey Bingo $2 Collection Empty Folder Only (No Coins Included)', price: 7.75, delivery: 0, basis: 'Buy It Now', skip: true, skipReason: 'Empty folder/packaging only, explicitly no coins included; not a coin sale.' },
    { title: '2026 Australian Bluey and Bingo $2 Coloured Coin PNC - Stamp & Coin Cover', price: 60.00, delivery: 10.95, basis: 'Buy It Now', held: true, holdReason: 'Names both characters for one PNC cover; unclear whether s3_pnc_bluey, s3_pnc_bingo, or a bundle. Held pending.' },
    { title: '2026 Bluey $2 Uncirculated Folder and seal-tube Set 7 COINS FREE EXP SHIPPING', price: 49.99, delivery: 0, basis: 'Buy It Now', productId: 'batch3-set-7coin-15', status: 'excluded', medianEligible: false },
    { title: '2026 Australia Full 5 of Bluey Privy Mark UNC $2 Coin in Card FREE EXPRESS Shipp', price: 139.95, delivery: 0, basis: 'Buy It Now', productId: 'batch6-privy-set5-01', status: 'excluded', medianEligible: false },
    { title: '2024 Bluey postal pneumatic cover coloured coin', price: 187.65, delivery: 7.51, basis: 'Auction (4 bids)', held: true, holdReason: 'Likely "postal numismatic cover" (PNC) typo; 2024 PNC character/design not specified among ~10 catalogue variants. Held pending.' },
    { title: '1 x 2026 $2 Bluey Coloured Till Coin bag Set (1 x Sealed UNC RAM Bags)', price: 77.00, delivery: 14.00, basis: 'Best Offer (accepted price unknown)', held: true, holdReason: 'Single sealed RAM bag of Bluey till coins; quantity inside the bag not stated. Held pending.' },
    { title: '2026 Bluey2 $2 Bluey & Bingo Till Coins Set With Cardboard Package Express Post', price: 11.80, delivery: 0, basis: 'Buy It Now', productId: 'batch3-lot-pair-09', status: 'excluded', medianEligible: false },
    { title: '2027 $1 Bluey uncirculated coin on RAM display card. Ready to ship', price: 27.50, delivery: 0, basis: 'Buy It Now', productId: 's4_cricket_unc', status: 'confirmed_sold', medianEligible: true, note: 'Title omits "Cricket" but 2027 is a Cricket-only catalogue year; lower-confidence match.' },
    { title: 'UNC 2025 BLUEY CHRISTMAS- $1 ONE DOLLAR COLOURED COIN RARE ONLY 125K MINTED', price: 32.50, delivery: 0, basis: 'Buy It Now', productId: 's2_xmas_unc', status: 'confirmed_sold', medianEligible: true },
    { title: 'Australia Impressions 2026 PNC $2 UNC Silver Proof Bluey The Heelers (In Stock)', price: 231.95, delivery: 6.63, basis: 'Buy It Now', productId: '76604951', status: 'confirmed_sold', medianEligible: true },
    { title: '2026 Australia Bluey Colorized Ag Silver Proof $2 Coin PCGS PR70DCAM - Top Pop', price: 338.63, delivery: 7.61, basis: 'Auction (2 bids)', productId: 's3_proof_silv', status: 'confirmed_sold', medianEligible: false, note: 'PCGS-graded; price reflects grading premium.' },
    { title: 'Australia 2025 $1 Bluey Christmas PCGS Graded PR69DCAM Coloured Silver Proof', price: 203.73, delivery: 7.61, basis: 'Auction (12 bids)', productId: 's2_xmas_silv', status: 'confirmed_sold', medianEligible: false, note: 'PCGS-graded; price reflects grading premium.' },
    { title: '2026 Bluey: $2 The Heelers Proof Limited-Edition PNC. 200 ONLY.', price: 220.00, delivery: 11.00, basis: 'Best Offer (accepted price unknown)', productId: '76604950', status: 'confirmed_sold', medianEligible: false },
    { title: '2026 $2 Two Dollar Bluey & Bingo UNC Colour Coin On Card Design Set + Gold Note', price: 39.95, delivery: 0, basis: 'Buy It Now', productId: 'batch3-lot-pair-13', status: 'excluded', medianEligible: false },
    { title: 'Bluey Bingo Set of 2 Coloured Coins Bucks 2026 Two Dollar Blue $2 Australia New', price: 15.95, delivery: 0, basis: 'Buy It Now', productId: 'batch3-lot-pair-08', status: 'excluded', medianEligible: false },
    { title: 'BLUEY 2026 FULL SET 0F 5 PLUS 2 X $2.00 COLOUR CHANGE COINS = 7 NEW SET', price: 75.00, delivery: 19.95, basis: 'Best Offer (accepted price unknown)', productId: 'batch3-set-7coin-14', status: 'excluded', medianEligible: false },
    { title: '2026 $2 Bluey & Bingo Coloured Coins Set Till Design 2x Coins', price: 8.89, delivery: 0, basis: 'Buy It Now', productId: 'batch3-lot-pair-09', status: 'excluded', medianEligible: false },
    { title: '2026 $2 BLUEY Bucks TWO DOLLAR AUSTRALIAN Coloured Coin Circulated RAM', price: 2.90, delivery: 2.49, basis: 'Best Offer (accepted price unknown)', productId: 's3_till_bluey', status: 'confirmed_sold', medianEligible: false },
    { title: 'Australia 2027 $1 Coloured Uncirculated Coin - Bluey Cricket.', price: 27.99, delivery: 0, basis: 'Buy It Now', productId: 's4_cricket_unc', status: 'confirmed_sold', medianEligible: true },
  ]},
];

let sql = ['BEGIN;'];
for (const [pid, name] of NEW_PRODUCTS) {
  sql.push(`INSERT INTO products(product_id, name) VALUES (${esc(pid)}, ${esc(name)}) ON CONFLICT (product_id) DO NOTHING;`);
}

let totalConfirmed = 0, totalExcluded = 0, totalHeld = 0, totalSkipped = 0;
const batchIds = [];
for (const batch of BATCHES) {
  const batchLabel = `sold-listings-batch${batch.n}-${batch.date}`;
  const heldLabel = `sold-paste-batch${batch.n}-${batch.date.replace(/-/g, '')}-held`;
  batchIds.push(batchLabel, heldLabel);
  let csvRow = 0;
  for (const row of batch.rows) {
    csvRow += 1;
    if (row.skip) { totalSkipped++; continue; }
    const dateSold = row.dateOverride || batch.date;
    const seedStr = `${batch.n}|${row.title}|${row.price}|${dateSold}|${csvRow}`;
    if (row.held) {
      totalHeld++;
      const listingId = 'manual-' + hash(seedStr, 16);
      const raw = {
        title: row.title, source: 'manual_upload', status: 'sold_unmatched',
        currency: 'AUD', condition: null, date_sold: dateSold,
        price_aud: String(row.price.toFixed(2)), listing_id: listingId, source_url: '',
        hold_reason: row.holdReason, buying_format: row.basis,
        delivery_aud: row.delivery ? String(row.delivery.toFixed(2)) : null,
        observation_source: `user-pasted sold ${dateSold} (batch ${batch.n}, entry ${csvRow}; no item URL supplied)`,
      };
      sql.push(`INSERT INTO sale_import_evidence(batch_id, csv_row, product_id, listing_id, raw_record, median_eligible) VALUES (${esc(heldLabel)}, ${csvRow}, NULL, ${esc(listingId)}, ${escJson(raw)}, false);`);
      continue;
    }
    const listingId = `batch${batch.n}-` + hash(seedStr, 24);
    const medianEligible = !!row.medianEligible;
    if (row.status === 'confirmed_sold') totalConfirmed++; else totalExcluded++;
    sql.push(`INSERT INTO listings(listing_id, product_id, title, price_aud, currency, condition, buying_format, date_sold, source, source_url, status) VALUES (${esc(listingId)}, ${esc(row.productId)}, ${esc(row.title)}, ${row.price}, 'AUD', NULL, ${esc(row.basis)}, ${esc(dateSold)}, ${esc(batchLabel)}, NULL, ${esc(row.status)});`);
    const raw = {
      batch: String(batch.n), title: row.title,
      source: `user-pasted sold ${dateSold} (requester brief text; no item URL supplied)`,
      csv_row: csvRow, in_scope: 'yes', price_aud: String(row.price.toFixed(2)), sold_date: dateSold,
      listing_id: listingId, coin_status: row.note || 'see note', price_basis: row.basis,
      review_note: row.note || null, delivery_aud: row.delivery ? String(row.delivery.toFixed(2)) : null,
      match_status: row.status === 'confirmed_sold' ? 'matched' : 'ambiguous-placeholder',
      product_type: row.productId, median_eligible: medianEligible,
    };
    sql.push(`INSERT INTO sale_import_evidence(batch_id, csv_row, product_id, listing_id, raw_record, median_eligible) VALUES (${esc(batchLabel)}, ${csvRow}, ${esc(row.productId)}, ${esc(listingId)}, ${escJson(raw)}, ${medianEligible});`);
  }
}
sql.push('COMMIT;');

fs.writeFileSync('/tmp/batch567.sql', sql.join('\n'), 'utf-8');
console.error(JSON.stringify({ totalConfirmed, totalExcluded, totalHeld, totalSkipped, batchIds }, null, 1));
