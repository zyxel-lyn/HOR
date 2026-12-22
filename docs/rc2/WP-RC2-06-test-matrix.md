# RC2 - WP-RC2-06: MATRIKS REGRESSION & ACCEPTANCE

Basis: 9fe940c2ffa5bf38a2e770baef3bc5a131b5ab29 (RC1: 369 passed, 1 skipped)

## Matriks uji

| # | Area | Positif | Negatif |
|---|---|---|---|
| 1 | Pause/Resume | PAUSED -> resume -> RUNNING, task berjalan | resume mission STOPPED ditolak nonzero |
| 2 | Start pada PAUSED | perilaku eksplisit (jalan ATAU tolak jelas) | tidak boleh exit 0 tanpa efek |
| 3 | Owner resolution | rearm -> READY, attempts tetap, evidence utuh | worker hidup -> ditolak |
| 4 | Owner resolution | accept-partial -> PARTIAL | run_id bukan milik task -> ditolak |
| 5 | Owner resolution | cancel -> CANCELLED | mission terminal -> ditolak |
| 6 | Concurrency | dua resolve bersamaan: satu menang, satu ditolak | tidak ada double rearm |
| 7 | Stale fencing token | token lama ditolak | - |
| 8 | PID reuse | creation time beda -> BLOCKED, tidak diklaim ulang | - |
| 9 | Provider error | failure_cause=PROVIDER_FAILURE | retry TIDAK otomatis (outcome UNKNOWN) |
| 10 | Terminal immutability | mission COMPLETED/FAILED tidak berubah | mission_to menolak |
| 11 | Invalid evidence | expected_content salah -> PARTIAL | tidak pernah VERIFIED |
| 12 | Automatic continuation | A -> B -> C dalam satu trigger | dependency dilanggar -> tidak jalan |
| 13 | Exit code contract | tiap perintah sesuai tabel | - |
| 14 | Report pada FAILED | pesan benar | laporan tidak ditandai sukses |

## Eksekusi

```
uv run --with pytest python -m pytest -q -p no:cacheprovider tests
sytrat: seluruh test lama tetap lulus + test baru lulus
runtime acceptance: hanya jika provider eksplisit terbukti tersedia
  (bns/* dan hrt/* sempat gagal pada pilot; tidak diulang tanpa bukti)
```

## Bukti yang harus disertakan pada laporan akhir

jumlah passed/failed/skipped persis, daftar test baru, dan diff source
(statistik per file) - bukan klaim lisan.
