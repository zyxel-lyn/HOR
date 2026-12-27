---
name: hor-agent-routing
description: "Use for coding or artifact analysis: route to OMP or REA."
version: 1.0.0
author: Herompea project (formerly HOR project)
license: MIT
metadata:
  hermes:
    tags: [hor, routing, multi-agent, omp, rea]
    related_skills: [hermes-omp-delegation]
---

# Herompea Agent Routing

Herompea (formerly HOR) = Hermes (orchestrator) + OMP (coding) + REA (reverse engineering).
The skill folder and skill name `hor-agent-routing` are kept for compatibility.
Skill ini dimuat otomatis di SETIAP sesi lewat `skills.auto_load`, sehingga
routing berlaku permanen tanpa diulang pengguna.

## Aturan routing

| Jenis pekerjaan | Agen |
|---|---|
| Coding: tulis/ubah/debug/refactor/test aplikasi | **OMP** |
| Reverse engineering artefak yang sah dan diizinkan | **REA** (MCP) |
| Perencanaan, koordinasi, verifikasi independen, laporan | **Hermes** |
| Campuran | Hermes mengatur urutan delegasi serial |

Pengguna tidak perlu menyebut nama agen.

## Cara mendelegasikan ke OMP

```bash
python "$env:HERMES_HOME\skills\hermes-omp-delegation\scripts\run_omp.py" \
  --task "<instruksi spesifik>" \
  --repo "<workspace absolut>" \
  --model hrt/deepseek-v4.1-flash-1214 \
  --timeout 400
```

Alternatif CLI langsung (wajib path absolut `bun.exe`, jangan `omp.cmd` di akun lain):
```
"$env:USERPROFILE\.bun\bin\bun.exe" "D:\omp\node_modules\@oh-my-pi\pi-coding-agent\dist\cli.js" -p "<instruksi>" --mode json
```

Provider wajib eksplisit (`hrt` atau `bns`). `hrt` terbukti berfungsi; `bns` upstream 503.
Jangan fallback diam-diam: laporkan bila provider gagal.

## Cara mendelegasikan ke REA

REA adalah MCP server bernama `rea` (stdio), terdaftar di
`$env:OMP_HOME\.omp\agent\mcp.json`:
```
node.exe  <rea>\node24\node-v24.24.0-win-x64\node.exe
args      <rea>\cli\node_modules\rea-agents\scripts\rea.mjs  mcp
```
Smoke handshake (read-only, tanpa target eksternal): `initialize` ->
`notifications/initialized` -> `tools/list`. Terverifikasi: `rea` 7.1.0, 285 tool.

## Verifikasi wajib

Jangan percaya klaim agen. Periksa sendiri: file hasil, jalankan test,
cocokkan angka. Bukti delegasi = output runner (`agent_end=True`, `stop=stop`)
atau respons MCP dengan `evidence_id`.

## Batas

- Jangan meminta atau menyimpan password di chat.
- Jangan mengubah ACL, akun, provider, atau runner tanpa persetujuan.
- Gunakan provider/model eksplisit.
- Delegasi serial, bukan paralel.
- AC6 tetap BLOCKED sampai execution policy `omp_runner` ditetapkan.
