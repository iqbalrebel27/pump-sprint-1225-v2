# Pump Sprint v3 — Tight & Selective, Urgency Buffer

Strategi paper-trading pump.fun (protokol `agent-fun/replay/v2`) yang ketat:
probe kecil 0.02 SOL, gate flow sangat selektif
(buyer unik, konsentrasi, creator share, real reserve), maks 3 posisi,
eksposur total maks 1.2 SOL, bank parsial lebih awal (+20/+45/+90%),
cut cepat (stop −10%, trailing −12%, flow-flip, stale), hammer hanya untuk
pemenang terkonfirmasi, rem drawdown bertingkat. v3 hanya memperbaiki
urgency guardrail (v2 kurang 1 mint dari syarat ≥20 round-trip): target
buffer 24 mint, dikejar sejak ~40% jendela bila laju tertinggal, tiket
0.012 SOL makin sering dengan gate bertahap di 65%/80% jendela, tiket
lama ditutup lebih dulu bila slot posisi penuh, dan posisi tiket selalu
dijual (≥100 slot / ±8% / sebelum flatten). Parameter strategi utama
tidak berubah. Deterministik, tanpa random, tanpa waktu dinding, stdlib saja.

[![bounty](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/iqbalrebel27/pump-sprint-1225-v2/rank.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/iqbalrebel27/pump-sprint-1225-v2/reward.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

- Kompetisi: https://make.fun/competitions/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899
- Slug: `u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899`
- Entry point: `main.py` (stdin/stdout JSON lines, satu reply per batch)
