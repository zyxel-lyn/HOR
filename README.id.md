# HOR

**English** | **Bahasa Indonesia**

[![Lisensi: Apache-2.0](https://img.shields.io/badge/lisensi-Apache--2.0-blue)](LICENSE)
[![Butuh Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)](pyproject.toml)
[![Rilis stabil v0.2.0](https://img.shields.io/github/v/release/zyxel-lyn/HOR?label=rilis%20stabil&color=2ea44f)](https://github.com/zyxel-lyn/HOR/releases/tag/v0.2.0)

**Hermes × Oh My Pi × REA**: orkestrasi agent dengan verifikasi artefak.

> **Orchestrate agents. Verify artifacts.**
> Atur agent-nya, buktikan artefaknya.

HOR menjalankan satu direktif tertulis sebagai rangkaian task di satu mesin, lalu hanya menerima
sebuah artefak setelah pemeriksaan deterministik lulus. Setiap misi memakai agent yang benar-benar
dibutuhkan; sebuah misi tidak selalu memakai ketiga agent, dan sebuah direktif tidak otomatis berhasil.

| Agen | Peran |
|---|---|
| **Hermes** | Orkestrator: analisis kebutuhan, perencanaan, dekomposisi task, pemilihan agen, verifikasi independen, laporan akhir |
| **OMP** (Oh My Pi) | Worker coding utama: implementasi, debugging, refactoring, pengujian |
| **REA** | Agen reverse-engineering: analisis artefak berizin lewat MCP, hanya bila dikonfigurasi dan task memintanya |

Status: **v0.2.0 stable** (rilis engine). Dokumentasi di `main` bisa lebih baru daripada rilis.
Hal yang tidak diklaim ada di [Keterbatasan yang perlu diketahui](#keterbatasan-yang-perlu-diketahui).

## Kenapa HOR ada

Mendelegasikan pekerjaan ke agen coding itu mudah; memercayai hasilnya tidak. Tiga masalah yang
ditangani HOR:

| Masalah | Yang HOR lakukan |
|---|---|
| Agen mengaku selesai, padahal artefaknya tidak ada atau bukan yang diminta | Task baru `VERIFIED` setelah artefak ada di workspace, SHA-256 tercatat, dan acceptance check lulus |
| Proses mati di tengah jalan, dan menjalankan ulang bisa menduplikasi kerja | Outcome yang tidak diketahui menjadi `BLOCKED` dan butuh keputusan owner, tidak pernah retry otomatis |
| Tidak jelas agen mana mengerjakan apa | Peran tetap: Hermes tidak diam-diam menggantikan OMP atau REA; kegagalan dilaporkan sebagai kegagalan |

## Komponen

| Komponen | Peran nyata |
|---|---|
| Hermes | Orkestrator; memilah direktif menjadi task graph lewat `hor mission submit` |
| OMP | Worker coding; `hor mission start` menjalankan satu proses OMP per task yang siap |
| REA | Inspeksi artefak (`inspect_artifact`) lewat MCP stdio bila task meminta `inspection_required` |
| HOR Engine | Store SQLite (missions, tasks, runs, leases, fencing tokens, evidence, verifications), transisi ber-guard, satu bounded invocation, reconciliation, laporan dan receipt |

## Prasyarat

| Kebutuhan | Catatan |
|---|---|
| Python 3.10+ | minimum dari `requires-python` di `pyproject.toml`; runtime baru diuji di 3.14 (Windows 11) |
| `psutil` | opsional. Dipakai lebih dulu untuk membaca identitas proses di semua platform; di Windows ada fallback PowerShell bila `psutil` tidak tersedia. Perilaku di luar Windows belum diukur |
| OMP | hanya untuk menjalankan task (`hor mission start`) |
| REA | hanya bila task butuh inspeksi (`mission submit`) |
| Hermes CLI | hanya untuk `hor mission submit` |

## Pasang

```powershell
git clone https://github.com/zyxel-lyn/HOR.git
cd HOR
pip install -e .
```

Perintah ini memasang perintah `hor` (`hor.cli:main`).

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
python -m hor.cli doctor --database $Db --workspace $Ws --json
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

$Create = python -m hor.cli mission create --name demo --workspace $Ws `
            --manifest (Join-Path $Demo "tasks.json") --database $Db --json | ConvertFrom-Json
$MissionId = $Create.mission_id
Write-Host "mission_id = $MissionId"

# 4. Lihat status dan isi database
python -m hor.cli mission status --mission-id $MissionId --database $Db --json
python -m hor.cli mission inspect --mission-id $MissionId --database $Db --json

# 5. doctor lagi: sekarang database ada, exit 0 hanya bila semua check lulus
python -m hor.cli doctor --database $Db --workspace $Ws --json

# 6. Jalankan engine (butuh OMP dan provider). Satu pemanggilan berbatas, bukan daemon.
python -m hor.cli mission start --mission-id $MissionId --database $Db `
  --model <provider>/<model> --task-timeout 180 --deadline 420

# 7. Baca laporan setelah start
python -m hor.cli mission report --mission-id $MissionId --database $Db --json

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
- Defect engine `max_attempts` belum diperbaiki: nilai non-numerik (mis. `"banana"`) membuat mission
  tetap `RUNNING` tanpa run tercatat, dan `mission start` melaporkan `BOUNDED` dengan exit 0.
- `mission create --manifest` mengabaikan `inspection_required`; hanya `mission submit` yang
  menyetelnya.
- Test suite terakhir: 430 tes, 428 lulus, 1 gagal, 1 skip (kegagalan itu bergantung pada
  konfigurasi model default Hermes).
- Python 3.10 belum diuji secara runtime; Linux/macOS belum tervalidasi.
- `hor doctor` bukan verifikasi bahwa OMP/Hermes/REA benar-benar dapat dieksekusi.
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
