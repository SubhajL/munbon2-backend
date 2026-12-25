"""Zero-dependency OpenPGP (gpg) and Ed25519 (openssl) custody primitives (W1-S4c-1)."""

from __future__ import annotations

import base64
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from enum import Enum
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Final, Protocol, runtime_checkable

GPG_ENCRYPTION_FORMAT: Final[str] = "openpgp-gpg/v1"
ED25519_SIGNING_ALGORITHM: Final[str] = "ed25519-openssl/v1"
ED25519_PKCS8_PREFIX: Final[bytes] = bytes.fromhex("302e020100300506032b657004220420")
ED25519_SPKI_PREFIX: Final[bytes] = bytes.fromhex("302a300506032b6570032100")
_MAX_KEY_FILE_BYTES: Final[int] = 65_536
_MAX_KEYRING_FILE_BYTES: Final[int] = 16 * 1024 * 1024
_MAX_SIGN_MESSAGE_BYTES: Final[int] = 65_600
_MINIMAL_PATH: Final[str] = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
_RECIPIENT_ID_RE: Final[re.Pattern[str]] = re.compile(r"^gpg-fpr:([0-9A-F]{40})$")
_B64URL_SIG_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]{86}$")
_HEX40_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9A-F]{40}$")
_SAFE_HOMEDIR_PARENT: Final[Path] = Path("/private/tmp") if Path("/private/tmp").is_dir() else Path("/tmp")
_COPY_KEYRING_NAMES: Final[tuple[str, ...]] = (
    "pubring.kbx",
    "pubring.gpg",
    "trustdb.gpg",
    "private-keys-v1.d",
)
_REJECTED_STATUS_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "BADMDC",
        "DECRYPTION_FAILED",
        "NO_SECKEY",
        "ERROR",
        "FAILURE",
        "NODATA",
        "UNEXPECTED",
        "BAD_PASSPHRASE",
        "MISSING_PASSPHRASE",
    }
)


class CryptoErrorCode(str, Enum):
    INVALID_KEY = "INVALID_KEY"
    INVALID_RECIPIENT = "INVALID_RECIPIENT"
    SIGN_FAILED = "SIGN_FAILED"
    DECRYPT_VERIFY_FAILED = "DECRYPT_VERIFY_FAILED"
    TOOL_FAILED = "TOOL_FAILED"
    UNSAFE_PATH = "UNSAFE_PATH"


class CryptoError(Exception):
    """Closed, redacted cryptographic adapter error carrying only a CryptoErrorCode."""

    def __init__(self, code: CryptoErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


def _minimal_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH") or _MINIMAL_PATH,
        "LC_ALL": "C",
    }
    if extra:
        env.update(extra)
    return env


def _openssl_env() -> dict[str, str]:
    return _minimal_env({"OPENSSL_CONF": "/dev/null"})


def _read_fd_bounded(
    fd: int,
    *,
    max_bytes: int,
    size_error: CryptoErrorCode,
    min_bytes: int = 1,
) -> bytes:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
    if st.st_size < min_bytes or st.st_size > max_bytes:
        raise CryptoError(size_error)
    chunks: list[bytes] = []
    total = 0
    while True:
        buf = os.read(fd, 8192)
        if not buf:
            break
        total += len(buf)
        if total > max_bytes:
            raise CryptoError(size_error)
        chunks.append(buf)
    if total < min_bytes:
        raise CryptoError(size_error)
    return b"".join(chunks)


def _read_regular_file_nofollow(
    path: Path,
    *,
    max_bytes: int = _MAX_KEY_FILE_BYTES,
    require_private_mode: bool = False,
) -> bytes:
    if not isinstance(path, Path):
        path = Path(path)
    if not path.is_absolute():
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
        if require_private_mode:
            if st.st_uid != os.geteuid() or (stat.S_IMODE(st.st_mode) & 0o077) != 0:
                raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
        return _read_fd_bounded(fd, max_bytes=max_bytes, size_error=CryptoErrorCode.INVALID_KEY)
    except CryptoError:
        raise
    except OSError:
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH) from None
    finally:
        os.close(fd)


def _strip_single_pem_block(data: bytes) -> bytes:
    """Decode a single generic -----BEGIN ...----- / -----END ...----- PEM block or return raw DER."""
    stripped = data.strip()
    if not stripped.startswith(b"-----"):
        return data
    lines = stripped.split(b"\n")
    if len(lines) < 3:
        raise CryptoError(CryptoErrorCode.INVALID_KEY)
    first = lines[0].rstrip(b"\r").strip()
    last = lines[-1].rstrip(b"\r").strip()
    if not (first.startswith(b"-----") and first.endswith(b"-----")):
        raise CryptoError(CryptoErrorCode.INVALID_KEY)
    if not (last.startswith(b"-----") and last.endswith(b"-----")):
        raise CryptoError(CryptoErrorCode.INVALID_KEY)
    body_lines: list[bytes] = []
    for line in lines[1:-1]:
        clean = line.rstrip(b"\r").strip()
        if clean.startswith(b"-----"):
            raise CryptoError(CryptoErrorCode.INVALID_KEY)
        body_lines.append(clean)
    try:
        return base64.b64decode(b"".join(body_lines), validate=True)
    except Exception:
        raise CryptoError(CryptoErrorCode.INVALID_KEY) from None


def parse_ed25519_private_der(pem_or_der: bytes) -> bytes:
    """Validate and return exact 48-byte RFC 8410 Ed25519 PKCS#8 v1 DER bytes."""
    if type(pem_or_der) is not bytes or not pem_or_der:
        raise CryptoError(CryptoErrorCode.INVALID_KEY)
    der = _strip_single_pem_block(pem_or_der)
    if len(der) != 48 or not der.startswith(ED25519_PKCS8_PREFIX):
        raise CryptoError(CryptoErrorCode.INVALID_KEY)
    return der


def parse_ed25519_public_der(pem_or_der: bytes) -> bytes:
    """Validate and return exact 44-byte RFC 8410 Ed25519 SPKI DER bytes."""
    if type(pem_or_der) is not bytes or not pem_or_der:
        raise CryptoError(CryptoErrorCode.INVALID_KEY)
    der = _strip_single_pem_block(pem_or_der)
    if len(der) != 44 or not der.startswith(ED25519_SPKI_PREFIX):
        raise CryptoError(CryptoErrorCode.INVALID_KEY)
    return der


def _encode_canonical_b64url(raw: bytes) -> str:
    encoded = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    if not _B64URL_SIG_RE.fullmatch(encoded):
        raise CryptoError(CryptoErrorCode.SIGN_FAILED)
    return encoded


def _decode_canonical_b64url_64(signature: str) -> bytes | None:
    if type(signature) is not str or not _B64URL_SIG_RE.fullmatch(signature):
        return None
    try:
        raw = base64.urlsafe_b64decode(signature + "==")
    except Exception:
        return None
    if len(raw) != 64:
        return None
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != signature:
        return None
    return raw


def _make_short_priv_dir(prefix: str) -> Path:
    try:
        raw = tempfile.mkdtemp(prefix=prefix, dir=str(_SAFE_HOMEDIR_PARENT))
        path = Path(raw)
        os.chmod(path, 0o700)
        return path
    except OSError:
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH) from None


def _write_excl_0600(directory: Path, name: str, data: bytes) -> Path:
    target = directory / name
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags, 0o600)
    except OSError:
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH) from None
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise CryptoError(CryptoErrorCode.TOOL_FAILED)
            view = view[written:]
    except CryptoError:
        raise
    except OSError:
        raise CryptoError(CryptoErrorCode.TOOL_FAILED) from None
    finally:
        os.close(fd)
    return target


def _kill_gpg_homedir(homedir: Path, *, gpgconf_bin: str = "gpgconf") -> None:
    try:
        subprocess.run(
            [gpgconf_bin, "--homedir", str(homedir), "--kill", "all"],
            check=False,
            capture_output=True,
            env=_minimal_env({"HOME": str(homedir)}),
            timeout=10,
        )
    except Exception:
        return


def _read_dir_file_nofollow(
    dir_fd: int,
    name: str,
    *,
    max_bytes: int,
    min_bytes: int = 1,
) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError:
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH) from None
    try:
        return _read_fd_bounded(
            fd,
            max_bytes=max_bytes,
            size_error=CryptoErrorCode.UNSAFE_PATH,
            min_bytes=min_bytes,
        )
    except OSError:
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH) from None
    finally:
        os.close(fd)


def _copy_recovery_keyring(src: Path, dst: Path) -> None:
    if not isinstance(src, Path) or not src.is_absolute():
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        src_fd = os.open(src, dir_flags)
    except OSError:
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH) from None
    try:
        src_st = os.fstat(src_fd)
        if (
            not stat.S_ISDIR(src_st.st_mode)
            or src_st.st_uid != os.geteuid()
            or (stat.S_IMODE(src_st.st_mode) & 0o077) != 0
        ):
            raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
        for name in _COPY_KEYRING_NAMES:
            try:
                item_st = os.lstat(name, dir_fd=src_fd)
            except FileNotFoundError:
                continue
            except OSError:
                raise CryptoError(CryptoErrorCode.UNSAFE_PATH) from None
            if stat.S_ISLNK(item_st.st_mode):
                raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
            if name == "private-keys-v1.d":
                if not stat.S_ISDIR(item_st.st_mode):
                    raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
                sub_fd = os.open(name, dir_flags, dir_fd=src_fd)
                try:
                    sub_st = os.fstat(sub_fd)
                    if (
                        not stat.S_ISDIR(sub_st.st_mode)
                        or sub_st.st_uid != os.geteuid()
                        or (stat.S_IMODE(sub_st.st_mode) & 0o077) != 0
                    ):
                        raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
                    out_dir = dst / name
                    os.mkdir(out_dir, 0o700)
                    os.chmod(out_dir, 0o700)
                    for child_name in os.listdir(sub_fd):
                        c_st = os.lstat(child_name, dir_fd=sub_fd)
                        if stat.S_ISLNK(c_st.st_mode):
                            raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
                        if not stat.S_ISREG(c_st.st_mode):
                            raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
                        if child_name.endswith(".key"):
                            c_data = _read_dir_file_nofollow(
                                sub_fd,
                                child_name,
                                max_bytes=_MAX_KEY_FILE_BYTES,
                                min_bytes=1,
                            )
                            _write_excl_0600(out_dir, child_name, c_data)
                finally:
                    os.close(sub_fd)
            else:
                if not stat.S_ISREG(item_st.st_mode):
                    raise CryptoError(CryptoErrorCode.UNSAFE_PATH)
                min_b = 0 if name in ("pubring.gpg", "trustdb.gpg") else 1
                data = _read_dir_file_nofollow(
                    src_fd,
                    name,
                    max_bytes=_MAX_KEYRING_FILE_BYTES,
                    min_bytes=min_b,
                )
                _write_excl_0600(dst, name, data)
    except CryptoError:
        raise
    except OSError:
        raise CryptoError(CryptoErrorCode.UNSAFE_PATH) from None
    finally:
        os.close(src_fd)


def _load_and_validate_recipient_pubkey(
    pubkey_path: Path,
    expected_recipient_id: str,
    *,
    gpg_bin: str = "gpg",
    gpgconf_bin: str = "gpgconf",
    timeout_seconds: float = 30.0,
) -> tuple[str, bytes]:
    match = _RECIPIENT_ID_RE.fullmatch(expected_recipient_id)
    if not match:
        raise CryptoError(CryptoErrorCode.INVALID_RECIPIENT)
    expected_fpr = match.group(1)
    pub_bytes = _read_regular_file_nofollow(pubkey_path, max_bytes=1_048_576)
    homedir = _make_short_priv_dir("mbs4cg-")
    try:
        staged_pub = _write_excl_0600(homedir, "recipient.gpg", pub_bytes)
        env = _minimal_env({"HOME": str(homedir)})
        try:
            proc = subprocess.run(
                [
                    gpg_bin,
                    "--homedir",
                    str(homedir),
                    "--show-keys",
                    "--with-colons",
                    "--no-keyring",
                    "--no-autostart",
                    "--disable-dirmngr",
                    "--no-options",
                    "--no-random-seed-file",
                    "--batch",
                    "--no-tty",
                    str(staged_pub),
                ],
                capture_output=True,
                env=env,
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise CryptoError(CryptoErrorCode.TOOL_FAILED) from None
        if proc.returncode != 0:
            raise CryptoError(CryptoErrorCode.INVALID_RECIPIENT)
        try:
            output = proc.stdout.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise CryptoError(CryptoErrorCode.INVALID_RECIPIENT) from None
        pub_count = 0
        primary_fpr: str | None = None
        awaiting_primary_fpr = False
        for raw_line in output.split("\n"):
            line = raw_line.rstrip("\r")
            if line.startswith(("sec:", "ssb:")):
                raise CryptoError(CryptoErrorCode.INVALID_RECIPIENT)
            if line.startswith("pub:"):
                pub_count += 1
                awaiting_primary_fpr = True
                continue
            if line.startswith("sub:"):
                awaiting_primary_fpr = False
                continue
            if line.startswith("fpr:") and awaiting_primary_fpr:
                parts = line.split(":")
                if len(parts) < 10 or not _HEX40_RE.fullmatch(parts[9].upper()):
                    raise CryptoError(CryptoErrorCode.INVALID_RECIPIENT)
                primary_fpr = parts[9].upper()
                awaiting_primary_fpr = False
        if pub_count != 1 or primary_fpr != expected_fpr:
            raise CryptoError(CryptoErrorCode.INVALID_RECIPIENT)
        return f"gpg-fpr:{primary_fpr}", pub_bytes
    finally:
        _kill_gpg_homedir(homedir, gpgconf_bin=gpgconf_bin)
        shutil.rmtree(homedir, ignore_errors=True)


@runtime_checkable
class StreamCipher(Protocol):
    @property
    def encryption_format(self) -> str: ...

    @property
    def encryption_recipient_id(self) -> str: ...

    def validate_recipient(self) -> str: ...

    def open_encrypt_context(
        self,
    ) -> AbstractContextManager[tuple[tuple[str, ...], dict[str, str]]]: ...


@dataclass(frozen=True)
class GpgStreamCipher:
    """Asymmetric OpenPGP stream cipher backed by local gpg 2.4+."""

    recipient_pubkey_path: Path
    expected_recipient_id: str
    gpg_bin: str = "gpg"
    gpgconf_bin: str = "gpgconf"
    timeout_seconds: float = 30.0

    @property
    def encryption_format(self) -> str:
        return GPG_ENCRYPTION_FORMAT

    @property
    def encryption_recipient_id(self) -> str:
        return self.expected_recipient_id

    @staticmethod
    def validate_recipient_pubkey(
        pubkey_path: Path,
        expected_recipient_id: str,
        *,
        gpg_bin: str = "gpg",
        timeout_seconds: float = 30.0,
    ) -> str:
        recipient_id, _ = _load_and_validate_recipient_pubkey(
            pubkey_path,
            expected_recipient_id,
            gpg_bin=gpg_bin,
            timeout_seconds=timeout_seconds,
        )
        return recipient_id

    def validate_recipient(self) -> str:
        recipient_id, _ = _load_and_validate_recipient_pubkey(
            self.recipient_pubkey_path,
            self.expected_recipient_id,
            gpg_bin=self.gpg_bin,
            gpgconf_bin=self.gpgconf_bin,
            timeout_seconds=self.timeout_seconds,
        )
        return recipient_id

    def build_encrypt_argv(self, *, homedir: Path) -> tuple[str, ...]:
        return (
            self.gpg_bin,
            "--homedir",
            str(homedir),
            "--batch",
            "--no-tty",
            "--no-options",
            "--no-keyring",
            "--no-autostart",
            "--disable-dirmngr",
            "--no-random-seed-file",
            "--trust-model",
            "always",
            "--encrypt",
            "--cipher-algo",
            "AES256",
            "--digest-algo",
            "SHA512",
            "--compress-algo",
            "none",
            "--recipient-file",
            str(homedir / "recipient.gpg"),
        )

    @contextmanager
    def open_encrypt_context(
        self,
    ) -> Iterator[tuple[tuple[str, ...], dict[str, str]]]:
        _, pub_bytes = _load_and_validate_recipient_pubkey(
            self.recipient_pubkey_path,
            self.expected_recipient_id,
            gpg_bin=self.gpg_bin,
            gpgconf_bin=self.gpgconf_bin,
            timeout_seconds=self.timeout_seconds,
        )
        homedir = _make_short_priv_dir("mbs4ce-")
        try:
            _write_excl_0600(homedir, "recipient.gpg", pub_bytes)
            argv = self.build_encrypt_argv(homedir=homedir)
            env = _minimal_env({"HOME": str(homedir)})
            yield argv, env
        finally:
            _kill_gpg_homedir(homedir, gpgconf_bin=self.gpgconf_bin)
            shutil.rmtree(homedir, ignore_errors=True)

    @contextmanager
    def open_decrypt_context(
        self,
        recovery_homedir_source: Path,
        *,
        status_fd: int,
    ) -> Iterator[tuple[tuple[str, ...], dict[str, str], Path]]:
        if type(status_fd) is not int or status_fd < 0:
            raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
        homedir = _make_short_priv_dir("mbs4cd-")
        try:
            _copy_recovery_keyring(recovery_homedir_source, homedir)
            argv = (
                self.gpg_bin,
                "--homedir",
                str(homedir),
                "--batch",
                "--no-tty",
                "--no-options",
                "--disable-dirmngr",
                "--no-random-seed-file",
                "--pinentry-mode",
                "loopback",
                "--status-fd",
                str(status_fd),
                "--decrypt",
            )
            env = _minimal_env({"HOME": str(homedir)})
            yield argv, env, homedir
        finally:
            _kill_gpg_homedir(homedir, gpgconf_bin=self.gpgconf_bin)
            shutil.rmtree(homedir, ignore_errors=True)

    @staticmethod
    def verify_decrypt_status(
        status_bytes: bytes,
        *,
        expected_recipient_id: str,
    ) -> None:
        match = _RECIPIENT_ID_RE.fullmatch(expected_recipient_id)
        if not match or type(status_bytes) is not bytes:
            raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
        expected_fpr = match.group(1)
        try:
            text = status_bytes.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED) from None

        begin_count = 0
        end_count = 0
        okay_count = 0
        integrity_count = 0
        key_count = 0
        for raw_line in text.split("\n"):
            line = raw_line.rstrip("\r")
            if not line.startswith("[GNUPG:] "):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            keyword = parts[1]
            if keyword in _REJECTED_STATUS_KEYWORDS:
                raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
            if keyword == "BEGIN_DECRYPTION":
                if begin_count != 0 or end_count != 0 or key_count != 1:
                    raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
                begin_count += 1
            elif keyword == "END_DECRYPTION":
                if begin_count != 1 or end_count != 0:
                    raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
                end_count += 1
            elif keyword == "DECRYPTION_OKAY":
                if begin_count != 1 or end_count != 0:
                    raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
                okay_count += 1
            elif keyword == "GOODMDC":
                if begin_count != 1 or end_count != 0:
                    raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
                integrity_count += 1
            elif keyword == "DECRYPTION_INFO":
                if begin_count != 1 or end_count != 0:
                    raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
                if len(parts) >= 5 and parts[4].isascii() and parts[4].isdigit() and int(parts[4]) > 0:
                    integrity_count += 1
            elif keyword == "DECRYPTION_KEY":
                if begin_count != 0 or end_count != 0 or key_count != 0:
                    raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
                if len(parts) < 4 or parts[3].upper() != expected_fpr:
                    raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)
                key_count += 1

        if not (begin_count == 1 and end_count == 1 and okay_count == 1 and key_count == 1 and integrity_count >= 1):
            raise CryptoError(CryptoErrorCode.DECRYPT_VERIFY_FAILED)


@dataclass(frozen=True)
class OpenSSLEd25519Signer:
    """Asymmetric Ed25519 ReceiptSigner backed by local OpenSSL pkeyutl."""

    key_id: str
    private_key_path: Path
    openssl_bin: str = "openssl"
    timeout_seconds: float = 15.0

    @property
    def algorithm(self) -> str:
        return ED25519_SIGNING_ALGORITHM

    def sign(self, message: bytes) -> str:
        if type(message) is not bytes or len(message) < 1 or len(message) > _MAX_SIGN_MESSAGE_BYTES:
            raise CryptoError(CryptoErrorCode.SIGN_FAILED)
        key_bytes = _read_regular_file_nofollow(
            self.private_key_path,
            require_private_mode=True,
        )
        der_key = parse_ed25519_private_der(key_bytes)
        tmp_dir = _make_short_priv_dir("mbs4cs-")
        try:
            msg_file = _write_excl_0600(tmp_dir, "msg.bin", message)
            sig_file = tmp_dir / "sig.bin"
            try:
                proc = subprocess.run(
                    [
                        self.openssl_bin,
                        "pkeyutl",
                        "-sign",
                        "-rawin",
                        "-keyform",
                        "DER",
                        "-inkey",
                        "/dev/stdin",
                        "-in",
                        str(msg_file),
                        "-out",
                        str(sig_file),
                    ],
                    input=der_key,
                    capture_output=True,
                    env=_openssl_env(),
                    timeout=self.timeout_seconds,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                raise CryptoError(CryptoErrorCode.SIGN_FAILED) from None
            if proc.returncode != 0:
                raise CryptoError(CryptoErrorCode.SIGN_FAILED)
            try:
                raw_sig = _read_regular_file_nofollow(sig_file, max_bytes=128)
            except CryptoError:
                raise CryptoError(CryptoErrorCode.SIGN_FAILED) from None
            if len(raw_sig) != 64:
                raise CryptoError(CryptoErrorCode.SIGN_FAILED)
            return _encode_canonical_b64url(raw_sig)
        except CryptoError:
            raise
        except OSError:
            raise CryptoError(CryptoErrorCode.SIGN_FAILED) from None
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


class OpenSSLEd25519Verifier:
    """Asymmetric Ed25519 ReceiptVerifier enforcing an explicit (algorithm, key_id) allowlist."""

    def __init__(
        self,
        allowed_keys: Mapping[tuple[str, str], Path],
        *,
        openssl_bin: str = "openssl",
        timeout_seconds: float = 15.0,
    ) -> None:
        self._allowed_keys = dict(allowed_keys)
        self._openssl_bin = openssl_bin
        self._timeout_seconds = timeout_seconds

    def verify(
        self,
        message: bytes,
        *,
        algorithm: str,
        key_id: str,
        signature: str,
    ) -> bool:
        if type(message) is not bytes or len(message) < 1 or len(message) > _MAX_SIGN_MESSAGE_BYTES:
            return False
        if type(algorithm) is not str or type(key_id) is not str or algorithm != ED25519_SIGNING_ALGORITHM:
            return False
        pub_path = self._allowed_keys.get((algorithm, key_id))
        if pub_path is None:
            return False
        raw_sig = _decode_canonical_b64url_64(signature)
        if raw_sig is None:
            return False
        try:
            key_bytes = _read_regular_file_nofollow(pub_path)
            der_pub = parse_ed25519_public_der(key_bytes)
        except CryptoError:
            return False
        tmp_dir: Path | None = None
        try:
            tmp_dir = _make_short_priv_dir("mbs4cv-")
            msg_file = _write_excl_0600(tmp_dir, "msg.bin", message)
            sig_file = _write_excl_0600(tmp_dir, "sig.bin", raw_sig)
            proc = subprocess.run(
                [
                    self._openssl_bin,
                    "pkeyutl",
                    "-verify",
                    "-pubin",
                    "-rawin",
                    "-keyform",
                    "DER",
                    "-inkey",
                    "/dev/stdin",
                    "-in",
                    str(msg_file),
                    "-sigfile",
                    str(sig_file),
                ],
                input=der_pub,
                capture_output=True,
                env=_openssl_env(),
                timeout=self._timeout_seconds,
                check=False,
            )
            return proc.returncode == 0 and b"Signature Verified Successfully" in proc.stdout
        except (CryptoError, OSError, subprocess.SubprocessError):
            return False
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)
