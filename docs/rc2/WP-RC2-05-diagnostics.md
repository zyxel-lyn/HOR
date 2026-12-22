# RC2 - WP-RC2-05: PELAPORAN DIAGNOSTIK GAGAL/PARSIAL

Basis: 9fe940c2ffa5bf38a2e770baef3bc5a131b5ab29

## Masalah di RC1

1. `mission report` pada mission FAILED menjawab:
   `error: laporan belum ada: ... (jalankan start/resume dulu)`
   padahal FAILED terminal - tidak ada perintah yang dapat membuat laporan itu
   (HOR-F03).
2. Exit code tidak terdokumentasi:
   `cli.py:28  EXIT_OK, EXIT_USAGE, EXIT_REFUSED, EXIT_FAILED = 0, 1, 2, 3`
   `cli.py:302` memakai EXIT_REFUSED (2) untuk mission FAILED; `EXIT_FAILED` (3)
   didefinisikan tetapi tidak pernah dipakai (HOR-F05).
3. Verdict recovery hanya muncul pada output human saat proses berjalan;
   tidak ada catatan durable setelahnya.

## Desain RC2

### a. Kontrak exit code (didokumentasikan dan diuji)

| Exit | Arti |
|---|---|
| 0 | berhasil: mission COMPLETED / BOUNDED / PAUSED, atau perintah non-eksekusi sukses |
| 1 | kesalahan pemakaian (argumen salah) |
| 2 | DITOLAK: mission terminal, tidak RUNNING, recovery BLOCKED, atau budget habis |
| 3 | GAGAL: dipertahankan untuk kegagalan internal eksplisit (bila dipakai, harus diuji) |

Keputusan: mission FAILED tetap 2 (DITOLAK untuk melanjutkan), karena itu memang
penolakan eksekusi, bukan kegagalan internal CLI. Perubahan yang diperlukan adalah
dokumentasi + test, bukan mengubah nilai.

### b. Pesan yang benar untuk mission gagal

`mission report` pada mission terminal non-sukses:
```
mission FAILED - tidak ada laporan final.
  task: BLOCKED=1 VERIFIED=2
  lihat: mission status / mission inspect
  sebab kegagalan (diagnostik): <failure_cause>
```
Tidak boleh menyebut "jalankan start/resume dulu" untuk mission terminal.
Laporan TIDAK boleh ditandai completed atau success.

### c. Durable recovery records

Setiap keputusan recovery (verdict per run + next_action) ditulis ke tabel
`recovery_records` (run_id, verdict, reason, created_at, resolved_at, resolved_by)
sehingga audit setelahnya dapat melihat apa yang diputuskan, bukan hanya saat berjalan.

## Acceptance criteria

- mission FAILED -> report mencetak pesan di atas, exit 2.
- mission COMPLETED -> report tetap seperti sekarang (laporan + hash).
- recovery verdict tersimpan dan muncul di `inspect`.
- exit code tiap perintah sesuai tabel di atas (diuji untuk minimal 6 perintah).
