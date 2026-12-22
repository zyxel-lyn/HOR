"""RC2 (WP-RC2-04): klasifikasi PENYEBAB kegagalan, terpisah dari Outcome.

Prinsip: diagnostik TIDAK boleh mengubah outcome maupun retry eligibility.
Fungsi ini murni membaca fakta mentah dan memberi label sebab.
"""
from __future__ import annotations

from enum import Enum


class FailureCause(str, Enum):
    """Mengapa sebuah attempt gagal. Bukan pengganti Outcome."""

    PROVIDER_FAILURE = "PROVIDER_FAILURE"   # provider/model tidak melayani
    TASK_FAILURE = "TASK_FAILURE"           # worker selesai, hasilnya tidak diterima
    TIMEOUT = "TIMEOUT"                     # melewati batas waktu
    CANCELLED = "CANCELLED"                 # dibatalkan
    UNKNOWN_CAUSE = "UNKNOWN_CAUSE"         # tidak dapat dibuktikan


def classify_cause(exit_code, agent_end, final_stop_reason, *,
                   timed_out: bool = False, cancelled: bool = False,
                   usage_total_tokens: int | None = None,
                   repeated_error: bool = False, verification_failed: bool = False,
                   provider_error: bool = False) -> FailureCause:
    """Tentukan penyebab kegagalan dari fakta mentah.

    Bukti provider yang dipakai (semua harus bisa dilihat di fakta run):
    - errornya berulang ATAU usage 0 token pada stream error,
    - final_stop_reason == 'error',
    - exit_code tidak 0 / agent_end False.

    Catatan: TIDAK ADA bukti di sini yang boleh dipakai untuk menyimpulkan
    bahwa task aman diulang. Itu tetap keputusan outcome + retry policy.
    """
    if cancelled:
        return FailureCause.CANCELLED
    if timed_out:
        return FailureCause.TIMEOUT

    if final_stop_reason == "error":
        # provider gagal melayani bila stream error tanpa token terpakai
        if provider_error or repeated_error or usage_total_tokens == 0:
            return FailureCause.PROVIDER_FAILURE
        return FailureCause.UNKNOWN_CAUSE

    if exit_code == 0 and agent_end:
        if verification_failed:
            return FailureCause.TASK_FAILURE
        return FailureCause.UNKNOWN_CAUSE

    return FailureCause.UNKNOWN_CAUSE


def is_retry_eligible(cause: FailureCause) -> bool:
    """Diagnostik TIDAK memberi izin retry.

    Selalu False kecuali nanti ada kebijakan retry eksplisit yang disetujui
    pemilik. Ini sengaja: failure cause bukan bukti tidak ada efek samping.
    """
    return False
