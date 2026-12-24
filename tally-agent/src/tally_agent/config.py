"""Agent configuration and Windows DPAPI secret protection helpers."""

import base64
import ctypes
import ctypes.wintypes
import socket
import sys
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    """Typed environment settings for the local Tally Windows agent."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    finpilot_api_base_url: str = "http://127.0.0.1:8000/api/v1"
    finpilot_connection_id: str = Field(min_length=32)
    finpilot_agent_token: SecretStr

    tally_host: str = "http://127.0.0.1"
    tally_port: int = 9000
    tally_timeout_seconds: float = 10.0
    tally_max_retries: int = 3
    tally_retry_backoff_seconds: float = 0.5

    poll_interval_seconds: float = 15.0
    agent_hostname: str = Field(default_factory=socket.gethostname)
    execution_log_path: Path = Path("logs/tally_agent_execution.jsonl")
    log_level: str = "INFO"

    @property
    def tally_base_url(self) -> str:
        return f"{self.tally_host.rstrip('/')}:{self.tally_port}"


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def dpapi_protect(plaintext: str) -> str:
    """Encrypt a secret string using Windows DPAPI (CurrentUser scope)."""
    if sys.platform != "win32":
        raise NotImplementedError("Windows DPAPI is only available on Windows hosts.")
    raw = plaintext.encode("utf-8")
    in_blob = _DataBlob(len(raw), ctypes.create_string_buffer(raw, len(raw)))
    out_blob = _DataBlob()
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob), "FinPilotTallyAgent", None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise OSError("Windows DPAPI CryptProtectData failed.")
    try:
        encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return base64.b64encode(encrypted).decode("ascii")
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(ciphertext_b64: str) -> str:
    """Decrypt a Windows DPAPI-protected base64 secret."""
    if sys.platform != "win32":
        raise NotImplementedError("Windows DPAPI is only available on Windows hosts.")
    encrypted = base64.b64decode(ciphertext_b64.encode("ascii"))
    in_blob = _DataBlob(len(encrypted), ctypes.create_string_buffer(encrypted, len(encrypted)))
    out_blob = _DataBlob()
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise OSError("Windows DPAPI CryptUnprotectData failed.")
    try:
        decrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return decrypted.decode("utf-8")
    finally:
        kernel32.LocalFree(out_blob.pbData)
