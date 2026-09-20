"""
AppContainer OS-level isolation abstraction for ADA (Phase 10B.3 / Phase 10B.4).

Provides SandboxPolicy configuration, AppContainer lifecycle management,
SID handling, Win32 PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES setup,
and network capability management under Windows 11.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
import logging
from pathlib import Path
import platform
import sys
import uuid
from typing import Any, Generator, Sequence

import ctypes
from ctypes import wintypes

logger = logging.getLogger(__name__)

# Win32 Constants
S_OK = 0
ERROR_ALREADY_EXISTS = 183
ERROR_NOT_FOUND = 2
SE_GROUP_ENABLED = 0x00000004
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009

# Capability SIDs (Well-Known AppContainer Capabilities)
CAPABILITY_INTERNET_CLIENT_SID = "S-1-15-3-1"
CAPABILITY_PRIVATE_NETWORK_SID = "S-1-15-3-3"


class NetworkMode(str, Enum):
    """Network isolation modes supported by SandboxPolicy."""
    DENY = "deny"
    ALLOW_INTERNET = "allow_internet"
    ALLOW_PRIVATE_NETWORK = "allow_private_network"

    @classmethod
    def from_str(cls, value: str | NetworkMode) -> NetworkMode:
        if isinstance(value, cls):
            return value
        val_str = str(value).lower().strip()
        for mode in cls:
            if mode.value == val_str:
                return mode
        raise SandboxConfigurationError(
            f"Invalid network_mode: {value!r}. Allowed modes: {[m.value for m in cls]}"
        )


class SandboxError(Exception):
    """Base exception for all sandbox-related failures."""


class SandboxCreationError(SandboxError):
    """Raised when AppContainer profile creation or SID derivation fails."""


class SandboxConfigurationError(SandboxError):
    """Raised when SandboxPolicy configuration or validation fails."""


class SandboxStartupError(SandboxError):
    """Raised when preparing STARTUPINFOEX or ProcThreadAttributeList fails."""


from ada.tools.execution.types import ExecutionMode


@dataclass(frozen=True)
class IsolationProfile:
    """
    Canonical policy governing physical OS process execution containment boundaries.

    Physical OS Security Boundaries:
    - SANDBOXED: AppContainer profile + Win32 Job Object (OS network isolation physically enforced).
    - HOST_CONTAINED: Host user token + Win32 Job Object (Job Object limits enforced;
      NetworkMode.DENY is NOT physically enforced at the OS level).
    """
    workspace_root: Path = Path("workspace")
    network_mode: NetworkMode | str = NetworkMode.DENY
    execution_mode: ExecutionMode | str = ExecutionMode.SANDBOXED

    def __init__(
        self,
        workspace_root: Path | str | None = None,
        network_mode: NetworkMode | str = NetworkMode.DENY,
        execution_mode: ExecutionMode | str = ExecutionMode.SANDBOXED,
        # Backward compatibility parameter for workspace path alias
        workspace_path: Path | str | None = None,
    ) -> None:
        ws = workspace_path if workspace_path is not None else (workspace_root if workspace_root is not None else Path("workspace"))

        # Validate network_mode
        mode = NetworkMode.from_str(network_mode)

        # Validate execution_mode
        ex_mode = ExecutionMode.from_str(execution_mode)

        # Validate workspace_root
        if not ws:
            raise SandboxConfigurationError("workspace_path cannot be empty")

        resolved_ws = Path(ws).resolve()

        if resolved_ws.is_file():
            raise SandboxConfigurationError(
                f"workspace_path must be a directory, got file: {resolved_ws}"
            )

        # Prevent pointing to root of filesystem or root of ADA repository
        ada_root = Path(__file__).resolve().parents[3]
        if resolved_ws == ada_root:
            raise SandboxConfigurationError(
                f"workspace_path cannot be the root ADA project folder ({ada_root})"
            )
        if resolved_ws.parent == resolved_ws or str(resolved_ws) == resolved_ws.anchor:
            raise SandboxConfigurationError(
                f"workspace_path cannot be a drive root ({resolved_ws})"
            )

        object.__setattr__(self, "workspace_root", resolved_ws)
        object.__setattr__(self, "network_mode", mode)
        object.__setattr__(self, "execution_mode", ex_mode)

    @property
    def enabled(self) -> bool:
        return self.execution_mode == ExecutionMode.SANDBOXED

    @property
    def workspace_path(self) -> Path:
        return self.workspace_root


# Backward-compatibility alias
SandboxPolicy = IsolationProfile


# Win32 Structures
class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Sid", ctypes.c_void_p),
        ("Attributes", wintypes.DWORD),
    ]


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.c_void_p),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", STARTUPINFOW),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class Win32Bindings:
    """Encapsulated Win32 API calls via ctypes."""

    def __init__(self) -> None:
        if platform.system() != "Windows":
            raise SandboxConfigurationError("AppContainerSandbox requires Windows OS")

        self.userenv = ctypes.WinDLL("userenv", use_last_error=True)
        self.advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        self._setup_prototypes()

    def _setup_prototypes(self) -> None:
        self.userenv.CreateAppContainerProfile.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.userenv.CreateAppContainerProfile.restype = ctypes.c_long

        self.userenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
        self.userenv.DeleteAppContainerProfile.restype = ctypes.c_long

        self.userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long

        self.advapi32.ConvertSidToStringSidW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.LPWSTR),
        ]
        self.advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

        self.advapi32.ConvertStringSidToSidW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.advapi32.ConvertStringSidToSidW.restype = wintypes.BOOL

        self.advapi32.FreeSid.argtypes = [ctypes.c_void_p]
        self.advapi32.FreeSid.restype = ctypes.c_void_p

        self.advapi32.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.advapi32.EqualSid.restype = wintypes.BOOL

        self.kernel32.InitializeProcThreadAttributeList.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self.kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL

        self.kernel32.UpdateProcThreadAttribute.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        self.kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL

        self.kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        self.kernel32.DeleteProcThreadAttributeList.restype = None

        self.kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        self.kernel32.LocalFree.restype = ctypes.c_void_p

    def derive_appcontainer_sid(self, name: str) -> tuple[int, ctypes.c_void_p]:
        psid = ctypes.c_void_p()
        hr = self.userenv.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(psid))
        return hr, psid

    def equal_sid(self, psid1: ctypes.c_void_p, psid2: ctypes.c_void_p) -> bool:
        return bool(self.advapi32.EqualSid(psid1, psid2))


class AppContainerSandbox:
    """Manages AppContainer profile lifecycle, SID pointers, and process startup attributes."""

    def __init__(
        self,
        policy: SandboxPolicy,
        appcontainer_name: str | None = None,
        bindings: Win32Bindings | None = None,
    ) -> None:
        self._policy = policy
        self._name = appcontainer_name or f"ADA_AC_{uuid.uuid4().hex[:12]}"
        self._bindings = bindings or Win32Bindings()

        self._psid: ctypes.c_void_p | None = None
        self._sid_string: str | None = None
        self._is_prepared: bool = False
        self._cap_sids: list[ctypes.c_void_p] = []
        self._cap_array: Any = None

    @property
    def policy(self) -> SandboxPolicy:
        return self._policy

    @property
    def name(self) -> str:
        return self._name

    @property
    def sid_string(self) -> str | None:
        return self._sid_string

    @property
    def is_prepared(self) -> bool:
        return self._is_prepared

    def prepare(self) -> None:
        """Creates the AppContainer profile and initializes SID pointers and capability arrays."""
        if self._is_prepared:
            return

        psid = ctypes.c_void_p()
        try:
            # 1. Convert network capabilities if required
            cap_sid_strs: list[str] = []
            if self._policy.network_mode == NetworkMode.ALLOW_INTERNET:
                cap_sid_strs.append(CAPABILITY_INTERNET_CLIENT_SID)
            elif self._policy.network_mode == NetworkMode.ALLOW_PRIVATE_NETWORK:
                cap_sid_strs.append(CAPABILITY_PRIVATE_NETWORK_SID)

            for sid_str in cap_sid_strs:
                cap_psid = ctypes.c_void_p()
                if not self._bindings.advapi32.ConvertStringSidToSidW(
                    sid_str, ctypes.byref(cap_psid)
                ):
                    err = self._bindings.kernel32.GetLastError()
                    raise SandboxCreationError(
                        f"Failed converting capability SID {sid_str} (Win32 error {err})"
                    )
                self._cap_sids.append(cap_psid)

            # Build SID_AND_ATTRIBUTES array if caps are present
            if self._cap_sids:
                CapArrayType = SID_AND_ATTRIBUTES * len(self._cap_sids)
                self._cap_array = CapArrayType()
                for i, cap_psid in enumerate(self._cap_sids):
                    self._cap_array[i].Sid = cap_psid
                    self._cap_array[i].Attributes = SE_GROUP_ENABLED
                p_caps = ctypes.cast(self._cap_array, ctypes.c_void_p)
                cap_count = len(self._cap_sids)
            else:
                p_caps = None
                cap_count = 0

            # 2. Create AppContainer Profile
            hr = self._bindings.userenv.CreateAppContainerProfile(
                self._name,
                self._name,
                "ADA AppContainer Sandbox Profile",
                p_caps,
                cap_count,
                ctypes.byref(psid),
            )
            if hr != S_OK:
                raise SandboxCreationError(
                    f"CreateAppContainerProfile failed for '{self._name}' (HRESULT 0x{hr & 0xFFFFFFFF:08X})"
                )

            self._psid = psid

            # 3. Convert SID to string representation
            string_ptr = wintypes.LPWSTR()
            if not self._bindings.advapi32.ConvertSidToStringSidW(
                self._psid, ctypes.byref(string_ptr)
            ):
                err = self._bindings.kernel32.GetLastError()
                raise SandboxCreationError(
                    f"ConvertSidToStringSidW failed (Win32 error {err})"
                )

            self._sid_string = string_ptr.value
            self._bindings.kernel32.LocalFree(string_ptr)
            self._is_prepared = True

        except Exception as e:
            self.cleanup()
            if not isinstance(e, SandboxError):
                raise SandboxCreationError(
                    f"Unexpected error during sandbox preparation: {e}"
                ) from e
            raise

    @contextmanager
    def create_startup_info_ex(
        self, base_startup_info: Any | None = None
    ) -> Generator[tuple[STARTUPINFOEXW, int], None, None]:
        """
        Context manager creating STARTUPINFOEXW with PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES.
        
        Yields:
            (si_ex, creation_flags) tuple where creation_flags includes EXTENDED_STARTUPINFO_PRESENT.
        """
        if not self._is_prepared or not self._psid:
            raise SandboxStartupError(
                "AppContainerSandbox must be prepared before generating STARTUPINFOEX"
            )

        attr_list_ptr: ctypes.c_void_p | None = None
        try:
            # 1. Determine size for ProcThreadAttributeList
            size = ctypes.c_size_t(0)
            self._bindings.kernel32.InitializeProcThreadAttributeList(
                None, 1, 0, ctypes.byref(size)
            )
            if size.value == 0:
                err = self._bindings.kernel32.GetLastError()
                raise SandboxStartupError(
                    f"InitializeProcThreadAttributeList size check failed (Win32 error {err})"
                )

            attr_list_buffer = (ctypes.c_char * size.value)()
            attr_list_ptr = ctypes.cast(attr_list_buffer, ctypes.c_void_p)

            if not self._bindings.kernel32.InitializeProcThreadAttributeList(
                attr_list_ptr, 1, 0, ctypes.byref(size)
            ):
                err = self._bindings.kernel32.GetLastError()
                raise SandboxStartupError(
                    f"InitializeProcThreadAttributeList failed (Win32 error {err})"
                )

            # 2. Setup SECURITY_CAPABILITIES struct
            sec_caps = SECURITY_CAPABILITIES()
            sec_caps.AppContainerSid = self._psid
            if self._cap_array:
                sec_caps.Capabilities = ctypes.cast(self._cap_array, ctypes.c_void_p)
                sec_caps.CapabilityCount = len(self._cap_sids)
            else:
                sec_caps.Capabilities = None
                sec_caps.CapabilityCount = 0
            sec_caps.Reserved = 0

            # 3. UpdateProcThreadAttribute
            res = self._bindings.kernel32.UpdateProcThreadAttribute(
                attr_list_ptr,
                0,
                PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(sec_caps),
                ctypes.sizeof(sec_caps),
                None,
                None,
            )
            if not res:
                err = self._bindings.kernel32.GetLastError()
                raise SandboxStartupError(
                    f"UpdateProcThreadAttribute SECURITY_CAPABILITIES failed (Win32 error {err})"
                )

            # 4. Construct STARTUPINFOEXW
            si_ex = STARTUPINFOEXW()
            if base_startup_info is not None:
                ctypes.memmove(
                    ctypes.byref(si_ex.StartupInfo),
                    ctypes.byref(base_startup_info),
                    min(ctypes.sizeof(si_ex.StartupInfo), ctypes.sizeof(base_startup_info)),
                )
            si_ex.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            si_ex.lpAttributeList = attr_list_ptr

            creation_flags = EXTENDED_STARTUPINFO_PRESENT
            yield si_ex, creation_flags

        finally:
            if attr_list_ptr:
                self._bindings.kernel32.DeleteProcThreadAttributeList(attr_list_ptr)

    def cleanup(self) -> None:
        """Idempotently cleans up the AppContainer profile and frees Win32 resources."""
        if self._psid:
            try:
                self._bindings.advapi32.FreeSid(self._psid)
            except Exception as e:
                logger.warning("Error freeing AppContainer PSID: %s", e)
            self._psid = None

        for cap_psid in self._cap_sids:
            try:
                self._bindings.kernel32.LocalFree(cap_psid)
            except Exception as e:
                logger.warning("Error freeing capability PSID: %s", e)
        self._cap_sids.clear()
        self._cap_array = None

        if self._name:
            try:
                self._bindings.userenv.DeleteAppContainerProfile(self._name)
            except Exception as e:
                logger.warning("Error deleting AppContainer profile '%s': %s", self._name, e)

        self._sid_string = None
        self._is_prepared = False

    def __enter__(self) -> AppContainerSandbox:
        self.prepare()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.cleanup()
