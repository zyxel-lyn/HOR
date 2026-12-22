MICRO-PATCH, satu file saja: src/hor/mission/directive.py

Tujuan: parser kriteria acceptance literal harus mendukung bentuk tanpa separator
("Tulis A.txt berisi A:alpha") dan literal dalam backtick, dan harus MENOLAK bentuk
yang tidak dapat dibaca aman (bukan diam-diam mengabaikannya).

Langkah 1. Tambahkan fungsi publik baru tepat di atas `def owner_acceptance`:

    def parse_literal(text: str) -> tuple[str, str | None]:
        """Baca kriteria acceptance literal dari satu requirement.

        Mengembalikan ('ok', nilai), ('unsupported', None) bila ada kata
        'berisi'/'contains'/'isi' tetapi literalnya tidak dapat dibaca aman,
        atau ('absent', None) bila memang tidak ada kriteria.
        """
        m = re.search(r"(?:berisi|contains|isi)\s*[:=]?\s*[`'\"]([^`'\"]+)[`'\"]", text, re.IGNORECASE)
        if m:
            return ("ok", m.group(1).strip())
        m = _CONTENT.search(text)
        if m:
            return ("ok", m.group("content").strip().rstrip(".,;"))
        if re.search(r"\b(?:berisi|contains|isi)\b", text, re.IGNORECASE):
            m2 = re.search(r"(?:berisi|contains|isi)\s+(\S+)\s*$", text, re.IGNORECASE)
            if m2 and re.fullmatch(r"[\w.\-/]+:[\w.\-/]+", m2.group(1)):
                return ("ok", m2.group(1))
            return ("unsupported", None)
        return ("absent", None)

Langkah 2. Ubah `owner_acceptance` supaya memakai `parse_literal`, bukan `_CONTENT`
langsung. Untuk tiap requirement:
  - stem = _artifact_of(text)
  - form, value = parse_literal(text)
  - bila stem dan form == "ok": catat value; bila stem sudah ada dengan nilai berbeda,
    set out[stem] = "" (perilaku sekarang dipertahankan)
  - bila stem dan form == "unsupported": set out[stem] = "" (ditandai tidak dapat dipakai)

Jangan ubah apa pun yang lain. Jangan sentuh file lain. Jangan ubah
`validate_hermes_compilation` (validator sudah menolak ketika nilai Owner "").

Setelah selesai, jalankan: python -m unittest tests.mission.test_final_correction
dan laporkan hasilnya apa adanya.
