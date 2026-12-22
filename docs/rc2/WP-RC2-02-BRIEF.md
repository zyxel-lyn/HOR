# WP-RC2-02 - FIX PAUSE/RESUME (PAKET KECIL)

Repo: D:\HOR_RC2 (branch hor-v0.2-rc2, Python >=3.10, Windows)

## Masalah terbukti (RC1)

- `src/hor/mission/runner.py::run()` hanya memindahkan mission ke RUNNING bila status PENDING.
  Untuk PAUSED/BLOCKED ia langsung `return` dengan `res.status = m["status"]`.
- `src/hor/cli.py::cmd_resume` hanya memanggil `_run_engine(args)`, tanpa transisi state.
- Akibatnya `mission resume` dan `mission start` pada mission PAUSED keluar exit 0 tanpa efek.

## Fakta pendukung

- `src/hor/mission/states.py` MISSION_ALLOWED: PAUSED -> {RUNNING, STOPPED}, BLOCKED -> {RUNNING, STOPPED}
- `src/hor/mission/store.py::mission_to()` adalah satu-satunya jalur transisi mission yang dijaga.
- Mission terminal tidak boleh berubah (`_MISSION_TERMINAL`).

## Perubahan yang diminta

1. Di `runner.py::run()`, bila status mission PAUSED atau BLOCKED:
   lakukan `self.store.mission_to(mission_id, MissionState.RUNNING, "runner", "resume dari <status>")`
   lalu lanjutkan eksekusi seperti biasa. Jangan return diam-diam.
2. Bila mission STOPPED atau terminal: pertahankan penolakan dengan pesan jelas dan exit nonzero.
3. Tidak boleh silent success: bila tidak ada task yang dapat dijalankan, status hasil harus
   mencerminkan itu (bukan exit 0 tanpa alasan).
4. `cli.py`: pastikan `resume` dan `start` konsisten memakai jalur yang sama.

## Batasan

- Jangan mengubah RC1 di D:\HOR_WT_9fe940c.
- Jangan menyentuh repo BNB atau database produksi.
- Jangan melemahkan penolakan evidence invalid.
- Jangan mengubah semantik terminal mission immutability.

## Bukti yang harus dilaporkan

- File yang diubah + ringkasannya.
- Output test baru dan seluruh suite:
  `uv run --with pytest python -m pytest -q -p no:cacheprovider tests`
- Catatan: satu test `test_final_correction.py::SubmitEndToEnd::test_submit_persists_the_plan`
  sudah GAGAL di RC1 karena provider runtime, bukan karena kode. Jangan menghapusnya,
  jangan membuatnya di-skip. Sebutkan apa adanya.
