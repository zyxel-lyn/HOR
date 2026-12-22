# RC2 - WP-RC2-04: KLASIFIKASI PENYEBAB KEGAGALAN

Basis: 9fe940c2ffa5bf38a2e770baef3bc5a131b5ab29

## Yang sudah ada di RC1 (jangan diduplikasi)

`classify(exit_code, agent_end, final_stop_reason, answer, timed_out, cancelled, retry_policy)`
menghasilkan `Outcome`: SUCCESS, OUTCOME_UNKNOWN, TIMEOUT, CANCELLED, dan nilai retry terkait.
`may_retry(outcome, policy)` memutuskan retry otomatis.

Masalahnya: `Outcome` menjawab **apa hasilnya**, bukan **kenapa**.
Pada pilot nyata: `exit=1, agent_end=1, stop=error, outcome=UNKNOWN` -
tidak ada jejak bahwa penyebabnya provider yang mengembalikan error berulang
dengan usage 0 token.

## Desain RC2

Tambahkan field diagnostik terpisah `failure_cause` (bukan mengganti `outcome`):

| failure_cause | Kriteria |
|---|---|
| PROVIDER_FAILURE | final_stop_reason = error DAN (usage 0 token ATAU errorId berulang) DAN exit != 0 |
| TASK_FAILURE | worker selesai (exit 0) tetapi verifikasi mesin gagal |
| TIMEOUT | timed_out = true |
| CANCELLED | cancelled = true |
| UNKNOWN_CAUSE | selain di atas |

Aturan keras:
1. `failure_cause` **tidak** mengubah `outcome` dan **tidak** mengubah `may_retry`.
   Ini murni diagnostik. Provider failure tetap TIDAK aman diulang otomatis.
2. Disimpan di runs (kolom baru atau tabel `run_diagnostics`), ikut di `inspect`.
3. Tidak ada silent provider fallback: provider yang gagal dicatat namanya.

## Bukti yang mendasari

Pilot RC1, run 55d4f97c:
```
11 message_end  stopReason=error  errorId=135168  usage totalTokens=0
provider nine-router  model hrt/deepseek-v4.1-flash-1214
outcome UNKNOWN -> BLOCKED -> mission FAILED
```
Klasifikasi yang benar: PROVIDER_FAILURE, tetapi retry eligibility tetap
"tidak otomatis" karena outcome UNKNOWN.
