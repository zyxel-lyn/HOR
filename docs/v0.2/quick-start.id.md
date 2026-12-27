# Quick Start (Bahasa Indonesia)

Panduan ini memakai direktori demo sekali pakai di luar repository dan fixture sintetis. Jangan
memakai workspace proyek nyata atau data pribadi. Seluruh perintah diuji di Windows 11 dengan
PowerShell 5.1 dan Python 3.14: langkah 1 sampai 5 berjalan tanpa OMP, langkah 6 membutuhkan OMP dan
sebuah provider yang dapat dijangkau.

## 1. Pasang

```powershell
git clone https://github.com/zyxel-lyn/Herompea.git
cd Herompea
pip install -e .
python --version
```

Perintah `herompea` dipakai di seluruh panduan ini. Bila direktori `Scripts` Python belum masuk
`PATH`, bentuk setaranya adalah `python -m hor.cli` dengan argumen yang sama; alias kompatibilitas
`hor` juga tetap tersedia. Paket import tetap `hor`.

## 2. Siapkan direktori demo terpisah

```powershell
$Demo = Join-Path $env:TEMP ("hor-demo-" + [guid]::NewGuid().ToString("N").Substring(0,8))
$Ws   = Join-Path $Demo "workspace"
New-Item -ItemType Directory -Force -Path $Ws | Out-Null
$Db   = Join-Path $Demo "mission.db"
Get-ChildItem $Demo
```

`$Demo` unik dan langsung di bawah direktori sementara, jadi tidak berbagi nama dengan aplikasi lain
dan tidak menyentuh repo. Semua path harus absolut; `HOR_WORKSPACE` wajib absolut bila dipakai.

## 3. Manifest dua task

```powershell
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
```

`expected_content` diperlukan bila memakai acceptance deterministik: tanpa itu task berakhir
`PARTIAL` walau worker sukses, karena tidak ada yang dibandingkan.

## 4. Periksa lingkungan, lalu buat mission

```powershell
herompea doctor --database $Db --workspace $Ws --json
```

Di sini database belum ada, jadi `doctor` keluar dengan kode **2** dan mencetak `ok: false`. Itu
wajar: `doctor` tidak pernah membuat database.

```powershell
$Manifest = Join-Path $Demo "tasks.json"
$Create = herompea mission create --name demo --workspace $Ws --manifest $Manifest --database $Db --json | ConvertFrom-Json
$MissionId = $Create.mission_id
Write-Host "mission_id = $MissionId"
$MissionId
```

`$MissionId` diambil langsung dari output JSON, bukan diketik tangan, sehingga perintah berikut bisa
disalin apa adanya.

## 5. Lihat status dan isi database

```powershell
herompea mission status  --mission-id $MissionId --database $Db --json
herompea mission inspect --mission-id $MissionId --database $Db --json
herompea doctor --database $Db --workspace $Ws --json
```

`doctor` kini keluar **0** hanya bila semua pemeriksaan lulus, termasuk discovery OMP. Discovery OMP
membuktikan binary OMP ditemukan, bukan bahwa OMP dapat dieksekusi; `doctor` juga tidak memverifikasi
eksekusi Hermes maupun REA.

## 6. Jalankan engine (butuh OMP dan provider)

```powershell
herompea mission start --mission-id $MissionId --database $Db `
  --model <provider>/<model> --task-timeout 180 --deadline 420
```

Variabel yang perlu diganti hanya satu, `--model`. Nilainya wajib berbentuk `<provider>/<id>` dan
berasal dari instalasi OMP di mesin Anda, bukan dari repository ini:

1. Daftar model ada di konfigurasi OMP Anda: `~/.omp/agent/models.yml`, bagian `models:`. Entri di
   sana berbentuk `<provider>/<id>`.
2. Bila provider memakai gateway lokal, pastikan gateway itu hidup sebelum langkah ini.
3. Engine tidak melakukan fallback provider; model yang salah adalah kegagalan yang dilaporkan, bukan
   dialihkan diam-diam.

Jangan menaruh API key, token, atau endpoint privat di manifest, di `.env` repository, atau di folder
demo.

## 7. Baca laporannya

```powershell
herompea mission report --mission-id $MissionId --database $Db --json
```

Laporan ditulis di `workspace/evidence/mission-report-<8 digit id>.json` saat mission selesai dan
reconciliation lulus. `mission report` membaca laporan itu lalu mengisi kolom `report_path` dan
`report_sha256` pada mission; karena itu, setelah `mission report` sukses, laporan tersebut dapat
disebut sebagai bukti.

## 8. Bersihkan

```powershell
Remove-Item -Recurse -Force $Demo
```

Perintah itu hanya menghapus direktori `$Demo` yang dibuat pada langkah 2. Tidak ada layanan latar,
tidak ada file di luar direktori itu.

## Kapan task dianggap berhasil

Task menjadi `VERIFIED` bila artefak ada di dalam workspace, SHA-256-nya tercatat, dan acceptance
check lulus. Worker sendiri tidak boleh menjadi verifier. Kegagalan verifikasi membuat task
`PARTIAL`, bukan `VERIFIED`.

## Ringkasan migrasi package

Proyek ini sebelumnya bernama HOR dengan distribusi Python `hor`; sekarang distribusinya `herompea`.
Keduanya memasang paket import `hor/` dan launcher `hor` yang sama, jadi tidak dapat hidup
berdampingan. Bila environment Anda masih berisi `hor` lama, hapus dulu sebelum memasang Herompea:

```powershell
python -m pip uninstall hor
python -m pip install -e .
herompea --help
hor --help
```

Bila environment sudah berisi keduanya, hapus keduanya lalu pasang ulang dengan
`python -m pip uninstall hor herompea`. `HOR_*` dan paket import `hor` tidak berubah. Package `hor`
di PyPI adalah proyek lain dan bukan sumber instalasi. Prosedur lengkap:
[docs/v0.2/installation.md](installation.md#migrating-from-hor).
