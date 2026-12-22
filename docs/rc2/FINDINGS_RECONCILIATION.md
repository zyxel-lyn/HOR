# RC2 - REKONSILIASI TEMUAN HOR-F01 s/d HOR-F06

Basis RC1: 9fe940c2ffa5bf38a2e770baef3bc5a131b5ab29

| ID | Severity | Temuan RC1 | Rencana RC2 | WP |
|---|---|---|---|---|
| HOR-F01 | MAJOR | mission PAUSED tidak dapat dilanjutkan; resume/start exit 0 tanpa efek | runner memindahkan PAUSED/BLOCKED -> RUNNING lewat mission_to(); STOPPED ditolak nonzero | WP-RC2-02 |
| HOR-F02 | MINOR | start pada PAUSED juga tanpa efek | perilaku sama dengan resume (jalankan) atau penolakan jelas; diuji | WP-RC2-02 |
| HOR-F03 | INFO | pesan report menyesatkan untuk mission FAILED | pesan diagnostik benar; laporan tidak ditandai sukses | WP-RC2-05 |
| HOR-F04 | MAJOR | lease/pemulihan yatim: tidak ada resolusi pemilik maupun diagnostik CLI | `mission resolve` + recovery records durable | WP-RC2-03, 05 |
| HOR-F05 | MINOR | EXIT_FAILED didefinisikan tetapi tidak dipakai; kontrak exit tidak terdokumentasi | dokumentasi + test kontrak; mission FAILED tetap exit 2 | WP-RC2-05 |
| HOR-F06 | INFO | kegagalan provider tidak dibedakan di evidence | field diagnostik failure_cause terpisah dari outcome | WP-RC2-04 |

## Catatan

- Tidak ada temuan yang ditutup hanya dengan mengubah dokumen: setiap baris
  memiliki WP dan test yang harus lulus.
- HOR-F01/F04 adalah yang paling berdampak pada operasi BNB (mission berhenti
  diam-diam), sedangkan HOR-F06 penting agar kegagalan provider tidak disalahkan
  pada HOR atau pada kode BNB.
