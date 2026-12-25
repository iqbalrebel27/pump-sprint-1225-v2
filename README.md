# Pump Sprint v2 — Tight & Selective

Strategi paper-trading pump.fun (protokol `agent-fun/replay/v2`) versi kedua
yang jauh lebih ketat: probe kecil 0.02 SOL, gate flow sangat selektif
(buyer unik, konsentrasi, creator share, real reserve), maks 3 posisi,
eksposur total maks 1.2 SOL, bank parsial lebih awal (+20/+45/+90%),
cut cepat (stop −10%, trailing −12%, flow-flip, stale), hammer hanya untuk
pemenang terkonfirmasi, rem drawdown bertingkat, dan tiket urgency kecil
0.012 SOL di paruh akhir jendela agar guardrail ≥20 mint round-trip
≥0.01 SOL terpenuhi tanpa mengorbankan net PnL. Deterministik, tanpa random,
tanpa waktu dinding, stdlib saja.

![slug](https://img.shields.io/badge/make.fun-u--anhtan7d123--pump--fun--6h--paper--sprint--dec--25--192eb899-blue)
![status](https://img.shields.io/badge/status-submitted-green)
![protocol](https://img.shields.io/badge/protocol-agent--fun%2Freplay%2Fv2-orange)

- Kompetisi: https://make.fun/competitions/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899
- Slug: `u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899`
- Entry point: `main.py` (stdin/stdout JSON lines, satu reply per batch)
