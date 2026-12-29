# Herompea

**English** | **Bahasa Indonesia**

[![Lisensi: Apache-2.0](https://img.shields.io/badge/lisensi-Apache--2.0-blue)](LICENSE)
[![Butuh Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)](pyproject.toml)
[![Rilis stabil v0.2.0](https://img.shields.io/github/v/release/zyxel-lyn/Herompea?label=rilis%20stabil&color=2ea44f)](https://github.com/zyxel-lyn/Herompea/releases/tag/v0.2.0)

**Verification-First AI Agent Orchestration Engine**

**Hermes × Oh My Pi × REA**: orkestrasi agent dengan verifikasi artefak.

> **Orchestrate agents. Verify artifacts.**
> Atur agent-nya, buktikan artefaknya.

Herompea (sebelumnya HOR) menjalankan satu direktif tertulis sebagai rangkaian task di satu mesin, lalu hanya menerima
sebuah artefak setelah pemeriksaan deterministik lulus. Setiap misi memakai agent yang benar-benar
dibutuhkan; sebuah misi tidak selalu memakai ketiga agent, dan sebuah direktif tidak otomatis berhasil.

| Agen | Peran |
|---|---|
| **Hermes** | Orkestrator: analisis kebutuhan, perencanaan, dekomposisi task, pemilihan agen, verifikasi independen, laporan akhir |
| **OMP** (Oh My Pi) | Worker coding utama: implementasi, debugging, refactoring, pengujian |
| **REA** | Agen reverse-engineering: analisis artefak berizin lewat MCP, hanya bila dikonfigurasi dan task memintanya |

Status: **v0.2.0 stable** (rilis engine). Dokumentasi di `main` bisa lebih baru daripada rilis.
Hal yang tidak diklaim ada di [Keterbatasan yang perlu diketahui](#keterbatasan-yang-perlu-diketahui).

## Kenapa Herompea ada

Mendelegasikan pekerjaan ke agen coding itu mudah; memercayai hasilnya tidak. Tiga masalah yang
ditangani Herompea:

| Masalah | Yang Herompea lakukan |
|---|---|
| Agen mengaku selesai, padahal artefaknya tidak ada atau bukan yang diminta | Task baru `VERIFIED` setelah artefak ada di workspace, SHA-256 tercatat, dan acceptance check lulus |
| Proses mati di tengah jalan, dan menjalankan ulang bisa menduplikasi kerja | Outcome yang tidak diketahui menjadi `BLOCKED` dan butuh keputusan owner, tidak pernah retry otomatis |
| Tidak jelas agen mana mengerjakan apa | Peran tetap: Hermes tidak diam-diam menggantikan OMP atau REA; kegagalan dilaporkan sebagai kegagalan |

## Komponen

| Komponen | Peran nyata |
|---|---|
| Hermes | Orkestrator; memilah direktif menjadi task graph lewat `herompea mission submit` |
| OMP | Worker coding; `herompea mission start` menjalankan satu proses OMP per task yang siap |
| REA | Inspeksi artefak (`inspect_artifact`) lewat MCP stdio bila task meminta `inspection_required` |
| Herompea Engine | Store SQLite (missions, tasks, runs, leases, fencing tokens, evidence, verifications), transisi ber-guard, satu bounded invocation, reconciliation, laporan dan receipt |

## Prasyarat

| Kebutuhan | Catatan |
|---|---|
| Python 3.10+ | minimum dari `requires-python` di `pyproject.toml`; runtime baru diuji di 3.14 (Windows 11) |
| `psutil` | opsional. Dipakai lebih dulu untuk membaca identitas proses di semua platform; di Windows ada fallback PowerShell bila `psutil` tidak tersedia. Perilaku di luar Windows belum diukur |
| OMP | hanya untuk menjalankan task (`herompea mission start`) |
| REA | hanya bila task butuh inspeksi (`mission submit`) |
| Hermes CLI | hanya untuk `herompea mission submit` |

## Pasang

```powershell
git clone https://github.com/zyxel-lyn/Herompea.git
cd Herompea
pip install -e .
```

Perintah ini memasang perintah utama `herompea` dan tetap menyediakan `hor` sebagai alias kompatibilitas; keduanya menunjuk ke `hor.cli:main`.

Catatan: `herompea` di panduan ini ditulis tanpa direktori `Scripts` Python. Bila `Scripts` belum masuk
`PATH`, gunakan `python -m hor.cli` sebagai bentuk setara untuk perintah yang sama.

### Migrasi dari HOR

Herompea adalah nama baru proyek yang sebelumnya bernama HOR. Distribusi lama bernama `hor`,
distribusi baru `herompea`. Keduanya memasang paket import `hor/` yang sama dan launcher `hor` yang
sama, sehingga **tidak dapat hidup berdampingan** di satu environment: yang dipasang terakhir menimpa
file bersama.

Prosedur aman: hapus distribusi lama lebih dulu, lalu pasang Herompea dari checkout.

```powershell
python -m pip uninstall hor
python -m pip install -e .
herompea --help
hor --help
```

Bila environment sudah berisi keduanya, hapus keduanya lalu pasang ulang:
`python -m pip uninstall hor herompea`, kemudian `python -m pip install -e .`.

Yang tidak berubah: paket import tetap `hor`, variabel environment tetap `HOR_*`, dan skema database
tetap versi 0.2.0. Package `hor` di PyPI adalah proyek lain dan tidak boleh dipakai sebagai sumber
instalasi Herompea. Prosedur lengkap: [docs/v0.2/installation.md](docs/v0.2/installation.md#migrating-from-hor).

## Quick start

Panduan langkah demi langkah dengan PowerShell: **[docs/v0.2/quick-start.id.md](docs/v0.2/quick-start.id.md)**.
Semua perintah di bawah memakai direktori demo terpisah, bukan direktori source repository.

```powershell
# 1. Siapkan direktori demo sekali pakai (di luar repository)
$Demo  = Join-Path $env:TEMP ("hor-demo-" + [guid]::NewGuid().ToString("N").Substring(0,8))
$Ws    = Join-Path $Demo "workspace"
New-Item -ItemType Directory -Force -Path $Ws | Out-Null
$Db    = Join-Path $Demo "mission.db"
$Repo  = (Get-Location).Path

# 2. Periksa lingkungan. doctor TIDAK membuat database.
herompea doctor --database $Db --workspace $Ws --json
#    Exit 2 wajar di sini: database belum ada.

# 3. Tulis manifest dua task, lalu buat mission
$Json = @'
{
  "tasks": [
    {"task_id": "numbers", "instruction": "Tulis file numbers.txt berisi tepat satu baris: 1 2 3", "deps": [], "expected_content": "1 2 3"},
    {"task_id": "total", "instruction": "Baca numbers.txt, tulis total.txt berisi: total=6", "deps": ["numbers"], "expected_content": "total=6"}
  ]
}
'@
# Tulis tanpa BOM: Set-Content -Encoding utf8 di PowerShell 5.1 menambah BOM,
# dan parser manifest menolak BOM UTF-8.
[System.IO.File]::WriteAllText((Join-Path $Demo "tasks.json"), $Json, (New-Object System.Text.UTF8Encoding($false)))

$Create = herompea mission create --name demo --workspace $Ws `
            --manifest (Join-Path $Demo "tasks.json") --database $Db --json | ConvertFrom-Json
$MissionId = $Create.mission_id
Write-Host "mission_id = $MissionId"

# 4. Lihat status dan isi database
herompea mission status --mission-id $MissionId --database $Db --json
herompea mission inspect --mission-id $MissionId --database $Db --json

# 5. doctor lagi: sekarang database ada, exit 0 hanya bila semua check lulus
herompea doctor --database $Db --workspace $Ws --json

# 6. Jalankan engine (butuh OMP dan provider). Satu pemanggilan berbatas, bukan daemon.
herompea mission start --mission-id $MissionId --database $Db `
  --model <provider>/<model> --task-timeout 180 --deadline 420

# 7. Baca laporan setelah start
herompea mission report --mission-id $MissionId --database $Db --json

# 8. Bersihkan: hanya direktori demo yang dibuat skrip ini
Remove-Item -Recurse -Force $Demo
```

### Memilih nilai `<provider>/<model>`

Model wajib memakai awalan provider, dan engine tidak melakukan fallback provider. Nilainya berasal
dari instalasi OMP di mesin Anda sendiri, bukan dari repository ini:

1. Lihat konfigurasi OMP yang sudah ada di mesin Anda (untuk OMP, daftar model ada di
   `~/.omp/agent/models.yml` pada bagian `models:`), atau tanyakan ke pengelola instalasi OMP Anda.
2. Ambil satu entri yang bentuknya `<provider>/<id>`, misalnya `provider/your-model-id`.
3. Bila provider memakai gateway lokal, pastikan gateway itu hidup sebelum `mission start`.

Jangan menaruh API key, token, atau endpoint privat di file mana pun di dalam repository. Kredensial
milik gateway, bukan milik `pyproject.toml` atau manifest.

### Tanpa OMP

Langkah 1 sampai 5 tetap dapat dijalankan tanpa OMP maupun provider: validasi task graph, penolakan
manifest tidak valid, dan bentuk state di SQLite semuanya terlihat. Hanya langkah 6 yang memerlukan
OMP.

### Tentang `doctor`

`doctor` memeriksa path absolut `--database`, keberadaan direktori induknya, keberadaan file
database, keberadaan dan keterulisan workspace, discovery OMP (`find_omp`), dan kemampuan membuka
database bila file itu sudah ada.

- Database baru belum ada pada pemeriksaan awal, sehingga `doctor` keluar **2**. Itu wajar.
- `doctor` **tidak** membuat database.
- Exit **0** setelah database dibuat hanya terjadi bila **semua** pemeriksaan lulus, termasuk
  discovery OMP.
- Discovery OMP hanya membuktikan binary OMP ditemukan, **bukan** bahwa OMP dapat dieksekusi.
- `doctor` **tidak** memverifikasi eksekusi Hermes maupun REA.

Exit code CLI: 0 sukses, 1 error pemakaian, 2 ditolak engine atau parser, 3 kegagalan saat eksekusi.

Contoh manifest dua task (`tasks.json`):

```json
{
  "tasks": [
    {"task_id": "numbers", "instruction": "Tulis file numbers.txt berisi tepat satu baris: 1 2 3", "deps": [], "expected_content": "1 2 3"},
    {"task_id": "total", "instruction": "Baca numbers.txt, tulis total.txt berisi: total=6", "deps": ["numbers"], "expected_content": "total=6"}
  ]
}
```

Dependency harus dinyatakan; graph dengan `task_id` duplikat, dependency tak dikenal, self-dependency,
siklus, atau `instruction` kosong ditolak sebelum ada yang ditulis.

## Keterbatasan yang perlu diketahui

- Release stabil tetap **v0.2.0**; dokumentasi `main` lebih baru daripada rilis.
- `max_attempts` wajib integer positif. Nilai lain (mis. `"banana"`, desimal, boolean, `null`)
  ditolak dengan exit 1 sebelum mission atau task ditulis. Baris lama di database yang masih
  menyimpan nilai non-integer ditolak secara terkontrol saat claim (exit 2) dan mission ditandai
  `BLOCKED`; pemulihan lewat keputusan owner (`mission reopen`). Nilai tidak pernah diganti default.
- `mission create --manifest` sekarang menyimpan `inspection_required` (boolean) ke task. Policy
  persisten itu menjadi dasar gate inspeksi: manifest yang hilang, rusak, atau berbeda tidak dapat
  menurunkan kewajiban inspeksi, dan evidence harus milik mission serta run yang sama.
- Penolakan claim dibedakan: batas terjadwal (`BOUNDED`, exit 0), contention sementara (lease,
  dependency belum VERIFIED, SQLite `SQLITE_BUSY`/`SQLITE_LOCKED` termasuk extended code seperti
  517, mission tidak lagi `RUNNING`; mission tetap `RUNNING`), dan kegagalan material (`BLOCKED`,
  exit 2; termasuk error SQLite lain seperti `no such table`, database readonly, atau disk I/O).
  Klasifikasi SQLite yang sama berlaku untuk penulisan pasca-claim (dispatch marker,
  `record_identity`); manifest attempt adalah file JSON di disk dan tidak menyentuh SQLite. Error
  store non-SQLite pada `record_identity` juga material; error SQLite tanpa `sqlite_errorcode` hanya
  transient bila pesannya menyebut database terkunci/busy (`database is locked`,
  `database table is locked`, `database is busy`; `no such table: busy_tasks` material). Error
  transient pasca-claim mencatat fakta run secara best effort dan mengembalikan task ke antrean
  (`RUNNING`, `BOUNDED`, exit 0).
  Mission `BLOCKED` dibuka kembali oleh owner lewat `mission reopen --mission-id <id> --reason <text>`,
  ditolak kecuali semua run in-flight berstatus `REARM_SAFE` atau `RESOLVED_BY_OWNER` — kecuali run
  yang masih `DISPATCHED` tanpa `worker_pid`, yang ditutup sebagai `ABORTED` dan task kembali `READY`;
  `mission submit` menyimpan workspace ke `tasks.artifact_dir`.
- Test suite deterministik terakhir: 484 tes, 482 lulus, 2 skip (kedua skip bersifat opt-in dan
  melaporkan dirinya sendiri: `HOR_REAL_HERMES=1` untuk Hermes nyata, `HOR_INTEGRATION=1` untuk OMP).
- Python 3.10 belum diuji secara runtime; Linux/macOS belum tervalidasi.
- `herompea doctor` bukan verifikasi bahwa OMP/Hermes/REA benar-benar dapat dieksekusi.
- Badge Python menunjukkan persyaratan versi paket, bukan kompatibilitas runtime yang telah teruji.

Daftar lengkap: [docs/v0.2/limitations.md](docs/v0.2/limitations.md).

## Pemilihan bahasa

Dokumentasi canonical tetap bahasa Inggris. Terjemahan Indonesia sengaja tidak menduplikasi seluruh
dokumen; ia ringkasan onboarding untuk developer Indonesia, dan bila ada perbedaan, dokumen Inggris
dan kode yang berlaku.

| Dokumen | Isi |
|---|---|
| [README.md](README.md) | canonical |
| [docs/v0.2/quick-start.id.md](docs/v0.2/quick-start.id.md) | quick start PowerShell, langkah demi langkah |
| [docs/v0.2/README.md](docs/v0.2/README.md) | indeks dokumentasi v0.2 |
| [docs/v0.2/cli-guide.md](docs/v0.2/cli-guide.md) | semua perintah dengan contoh |
| [docs/v0.2/limitations.md](docs/v0.2/limitations.md) | apa yang tidak diimplementasikan |

## Lisensi

Apache-2.0. Lihat [LICENSE](LICENSE).
