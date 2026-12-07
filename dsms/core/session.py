"""Session state of a DSMS client.

Every `DSMS` client has its own `Session`: the KItems it loaded, its KTypes
and its buffers for the next commit. Nothing is shared between clients, so
one process can serve several users with one client per user token.

SDK objects (KItems, KTypes, attachments, ...) remember the client they were
created with and use it for lazy loads and commits. While an object is being
built, the SDK uses the active client: the one whose method is running or the
one passed as `dsms=`. Outside of that, the active client is the client
created last in the current thread or task, and else the client created last
in the process, so that scripts and notebooks with one client keep working
without changes.
"""

import warnings
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from pydantic import BaseModel, PrivateAttr

if TYPE_CHECKING:
    from typing import Any, Dict, Iterator, Optional

    from dsms.core.dsms import DSMS
    from dsms.knowledge.kitem import KItem


_active: "ContextVar[Optional[DSMS]]" = ContextVar(
    "dsms_active_client", default=None
)
_last_created: "Optional[DSMS]" = None


def active_dsms(required: bool = True) -> "Optional[DSMS]":
    """Return the client that is active in the current context.

    Args:
        required: raise an error instead of returning `None` if no client
            has been created yet.
    """
    dsms = _active.get() or _last_created
    if dsms is None and required:
        raise RuntimeError(
            "No DSMS client. Please call DSMS() before using SDK objects."
        )
    return dsms


def _register(dsms: "DSMS") -> None:
    """Make a new client the active one in the current context and the
    fallback for the whole process."""
    global _last_created  # pylint: disable=global-statement
    _last_created = dsms
    _active.set(dsms)


@contextmanager
def _activated(dsms: "DSMS") -> "Iterator[DSMS]":
    token = _active.set(dsms)
    try:
        yield dsms
    finally:
        _active.reset(token)


def _forget_clients() -> None:
    """Forget the active and the last created client (for tests)."""
    global _last_created  # pylint: disable=global-statement
    _last_created = None
    _active.set(None)


class Buffers:
    """Buffers of KItems for synchronization with the DSMS backend"""

    def __init__(self) -> None:
        self.added: "Dict[str, Any]" = {}
        self.deleted: "Dict[str, Any]" = {}

    def clear(self) -> None:
        """Clear all buffers of KItems for synchronization with the DSMS backend"""
        self.added = {}
        self.deleted = {}


def _warn_class_access(name: str) -> None:
    warnings.warn(
        f"`Session.{name}` is deprecated and refers to the active client only. "
        f"Use `dsms.session.{name}` of your `DSMS` client instead.",
        DeprecationWarning,
        stacklevel=3,
    )


class _SessionMeta(type):
    """Class-level access as in SDK < 5.2, which had one session per process.
    Refers to the session of the active client."""

    @property
    def dsms(cls) -> "Optional[DSMS]":
        """Active client"""
        _warn_class_access("dsms")
        return active_dsms(required=False)

    @dsms.setter
    def dsms(cls, value: "Optional[DSMS]") -> None:
        warnings.warn(
            "Setting `Session.dsms` is deprecated. Each client has its own "
            "session now; pass the client to new objects, e.g. "
            "`KItem(..., dsms=client)`.",
            DeprecationWarning,
            stacklevel=2,
        )
        if value is None:
            _forget_clients()
        else:
            _register(value)

    @property
    def kitems(cls) -> "Dict[str, KItem]":
        """KItems of the active client"""
        _warn_class_access("kitems")
        return active_dsms().session.kitems

    @property
    def ktypes(cls) -> "Dict[str, Any]":
        """KTypes of the active client"""
        _warn_class_access("ktypes")
        return active_dsms().session.ktypes

    @property
    def buffers(cls) -> Buffers:
        """Buffers of the active client"""
        _warn_class_access("buffers")
        return active_dsms().session.buffers


class Session(metaclass=_SessionMeta):
    """Session state of one DSMS client."""

    def __init__(self, dsms: "DSMS") -> None:
        self.dsms: "DSMS" = dsms
        self.kitems: "Dict[str, KItem]" = {}
        self.ktypes: "Dict[str, Any]" = {}
        self.buffers: Buffers = Buffers()


class _ClientRef:
    """Reference from an SDK object to its client.

    Equal to any other reference, so that objects with the same data compare
    equal whichever client loaded them, and shared rather than copied by
    `copy` and `deepcopy`. Not pickled: an unpickled object uses the active
    client.
    """

    __slots__ = ("dsms",)

    def __init__(self, dsms: "Optional[DSMS]" = None) -> None:
        self.dsms = dsms

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _ClientRef)

    __hash__ = object.__hash__

    def __copy__(self) -> "_ClientRef":
        return self

    def __deepcopy__(self, memo: "Dict[int, Any]") -> "_ClientRef":
        return self

    def __reduce__(self):
        return (_ClientRef, ())


class ClientBoundModel(BaseModel):
    """Model that remembers the DSMS client it was created with."""

    _client: _ClientRef = PrivateAttr(default_factory=_ClientRef)

    def model_post_init(self, context: "Any", /) -> None:
        """Bind the object to the active client unless it already has one"""
        super().model_post_init(context)
        if self._client.dsms is None:
            self._client = _ClientRef(active_dsms(required=False))

    def __setattr__(self, name: str, value: "Any") -> None:
        # Validators run on assignment too and must use this object's client
        client = self._bound_client()
        if client is None or name.startswith("_"):
            super().__setattr__(name, value)
        else:
            with _activated(client):
                super().__setattr__(name, value)

    def _bind(self, dsms: "DSMS") -> None:
        """Use `dsms` for the requests of this object from now on."""
        self._client = _ClientRef(dsms)

    def _bound_client(self) -> "Optional[DSMS]":
        # Private attributes are set after validation, so validators of the
        # model see the active client, which is the one building the object.
        private = getattr(self, "__pydantic_private__", None) or {}
        ref = private.get("_client")
        return ref.dsms if ref is not None else None

    @property
    def dsms(self) -> "DSMS":
        """DSMS client of this object"""
        return self._bound_client() or active_dsms()

    @property
    def session(self) -> Session:
        """Session of the DSMS client of this object"""
        return self.dsms.session
