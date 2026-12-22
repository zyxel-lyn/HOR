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
                   verification_failed: bool = False,
                   provider_evidence: str | None = None) -> FailureCause:
    """Tentukan penyebab kegagalan dari fakta mentah yang EKSPLISIT.

    ``provider_evidence`` adalah bukti eksplisit dari adapter/runtime bahwa
    provider yang gagal (mis. pesan error tersanitasi dari lapisan API).
    ``final_stop_reason == 'error'`` SENDIRIAN bukan bukti provider failure:
    itu bisa berasal dari executor, tool, atau kesalahan lain.

    Tidak ada bukti di sini yang boleh dipakai untuk menyimpulkan bahwa task
    aman diulang. Itu tetap keputusan outcome + retry policy.
    """
    if cancelled:
        return FailureCause.CANCELLED
    if timed_out:
        return FailureCause.TIMEOUT

    if verification_failed:
        # Kegagalan pada tahap verifikasi, bukan pada eksekusi worker.
        return FailureCause.TASK_FAILURE

    if provider_evidence:
        return FailureCause.PROVIDER_FAILURE

    # stop reason error tanpa bukti provider: jangan menebak.
    return FailureCause.UNKNOWN_CAUSE


def is_retry_eligible(cause: FailureCause) -> bool:
    """Diagnostik TIDAK memberi izin retry.

    Selalu False kecuali nanti ada kebijakan retry eksplisit yang disetujui
    pemilik. Ini sengaja: failure cause bukan bukti tidak ada efek samping.
    """
    return False
