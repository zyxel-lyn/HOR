# RC2 - WP-RC2-01: KOREKSI PROPOSAL & ARSITEKTUR

Basis: 9fe940c2ffa5bf38a2e770baef3bc5a131b5ab29 (RC1, worktree D:\HOR_WT_9fe940c, tidak diubah)
Worktree RC2: D:\HOR_RC2, branch hor-v0.2.0-rc2

## 1. Koreksi klaim saya sendiri (dibaca ulang dari source RC1)

### Koreksi 1 - max_attempts=2 berarti TOTAL DUA percobaan, bukan "1 + 2 retry"

Bukti:
- `store.py:386`  `if t["attempts"] >= t["max_attempts"]: raise StoreError("percobaan habis")`
- `store.py:647`  `if may_retry(...) and t["attempts"] < t["max_attempts"]`
- `runner.py:72`  `max_attempts: int = 1` (default TaskSpec)
- `schema.py:31`  `max_attempts INTEGER NOT NULL DEFAULT 2`

Salah saya: pilot sebelumnya mencetak `MAX_ATTEMPTS: 3` dari
`MAX_ATTEMPTS + 1` di `supervisor_tick.py` (supervisor saya), dan saya sempat
menyebut "1 percobaan + 2 retry". Dengan max_attempts=2, HOR memberi total
DUA percobaan (1 awal + 1 retry). Proposal RC2 tidak boleh memakai istilah
"2 retry".

### Koreksi 2 - retry otomatis sudah ada, tetapi bergantung pada retry_policy

`may_retry(outcome, RetryPolicy(t["retry_policy"]))` sudah dipanggil di
`store.py:646` dan `:704`. Jadi HOR RC1 SUDAH punya jalur retry otomatis;
yang menentukan adalah `retry_policy` task (default `NEVER` dari runner).
Contoh nyata pilot: `retry_policy = 'never'` -> BLOCKED, tidak diulang.

Konsekuensi: masalahnya bukan "tidak ada retry", melainkan:
1. tidak ada klasifikasi penyebab kegagalan yang dapat dipakai keputusan;
2. `Outcome.OUTCOME_UNKNOWN` tidak bisa dibedakan dari kegagalan task biasa;
3. pemilik tidak punya mekanisme resolusi saat task BLOCKED.

### Koreksi 3 - side-effect certainty tidak pernah dijamin nol

`mark_run_facts` selalu menghapus lease dan resource_lock setelah run EXITED
(`store.py:692-693`) lalu memutuskan state. Itu benar untuk pelepasan sumber daya,
tetapi tidak membuktikan workspace tidak berubah. Proposal RC2 harus
menyatakan bahwa "tidak ada artefak" bukan bukti "tidak ada efek samping".

## 2. Prinsip arsitektur RC2 (dipertahankan)

- Terminal mission immutability: `store.py::mission_to` menolak perubahan bila
  mission sudah terminal (`_MISSION_TERMINAL`). TIDAK diubah.
- Pemisahan tiga konsep: worker execution success, machine verification,
  semantic verification. TIDAK diubah.
- Konservatisme: outcome tidak diketahui -> tidak diulang otomatis. TIDAK diubah.
- Tidak ada blind retry: PID mati, provider error, workspace bersih, atau lease
  kedaluwarsa BUKAN bukti aman diulang.

## 3. Batas proposal RC2

RC2 hanya:
- memperbaiki transisi state yang sah (pause/resume);
- menambah mekanisme resolusi pemilik yang eksplisit dan tercatat;
- menambah klasifikasi diagnostik (tanpa mengubah retry eligibility);
- melengkapi pelaporan dan kontrak exit code;
- menambah regression test.

RC2 TIDAK:
- membuka kembali mission terminal RC1;
- mengubah bukti/attempt historis;
- mengubah acceptance policy deterministik yang sudah menolak evidence invalid.
