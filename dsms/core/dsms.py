"""DSMS connection module"""

import functools
import os
import warnings
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional, Union
from uuid import UUID

from dotenv import load_dotenv

from dsms.apps.config import AppConfig
from dsms.apps.utils import _get_available_apps_specs
from dsms.core.configuration import Configuration, _as_bearer
from dsms.core.session import (
    ClientBoundModel,
    Session,
    _activated,
    _register,
)
from dsms.core.utils import _ping_backend
from dsms.knowledge.kitem import KItem
from dsms.knowledge.ktype import (
    CreateKTypeRequest,
    KType,
    KTypeSpec,
    KTypeSpecPayload,
    KTypeV2,
    ProcessSchema,
)
from dsms.knowledge.sparql_interface import SparqlInterface
from dsms.knowledge.utils import _search

from dsms.knowledge.utils import (  # isort:skip
    _add_group_member,
    _add_group_to_group,
    _commit,
    _create_group,
    _delete_group,
    _get_group_members,
    _get_group_subgroups,
    _get_kitem,
    _get_kitem_list,
    _get_ktypes_by_parent,
    _get_remote_ktypes,
    _get_process_schemas,
    _get_schema_data,
    _get_user_groups,
    _get_user_list,
    _remove_group_from_group,
    _remove_group_member,
    _update_group,
    _create_ktype,
    _delete_ktype_by_id,
    _export_archive,
    _export_ktype,
    _import_archive,
    _get_ktype_full,
    _list_ktypes_full,
    _restore_ktype_stash,
    _update_ktype_spec,
    get_user_by_id,
)

if TYPE_CHECKING:
    from pathlib import Path

    from dsms.core.session import Buffers
    from dsms.knowledge.archive import ArchiveImportReport, OnConflict
    from dsms.knowledge.groups import Group, GroupList, User
    from dsms.knowledge.properties.schema_data import KItemSchemaData
    from dsms.knowledge.search import KItemListModel, SearchResult


warnings.simplefilter("always", DeprecationWarning)


def _activating(method):
    """Run a method of `DSMS` with its client active, so that SDK objects
    built on the way use this client and not another one in the process."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with _activated(self):
            return method(self, *args, **kwargs)

    return wrapper


class DSMS:
    """
    General class for connecting and interfacing with DSMS.

    This class provides methods to connect to and interact with a DSMS (Data
    Space Management System) instance. It abstracts away the complexities of
    establishing connections and executing queries.

    Args:
        config (Configuration, optional): An optional Configuration object
            containing connection details. If not provided, default
            configurations will be used.
        env (str, optional): An optional string representing the path to the env-file.
            This can be used to select environment-specific configurations. Defaults to None.
        **kwargs: Configurations can also be set as additional keyword arguments instead of
            passing the path to an env-file or the Configuration-object itself.

    """

    def __init__(
        self,
        config: "Optional[Configuration]" = None,
        env: "Optional[str]" = None,
        **kwargs,
    ) -> None:
        """Initialize the DSMS object.
        Args:
            config (Configuration, optional): An optional Configuration object
                containing connection details. If not provided, default
                configurations will be used.
            env (str, optional): An optional string representing the path to the env-file.
                This can be used to select environment-specific configurations. Content
                of the env-file will be safely loaded using `python-dotenv`.
                Hence the env-variables will be pruned once the kernel is closed.
                Defaults to None.
            **kwargs: Configurations can also be set as additional keyword arguments instead of
                passing the path to an env-file or the Configuration-object itself.
        """

        self._config = None
        self._ktypes = None
        self._user_groups = None
        self._users = None
        self._session = Session(self)

        if env:
            if not os.path.exists(env):
                raise OSError(f"File `{env}` does not exist")
            loaded = load_dotenv(env, verbose=True)
            if not loaded:
                raise RuntimeError(f"Not able to parse .env file: {env}")

        if config is not None and not kwargs:
            self.config = config
        elif config is None:
            self.config = Configuration(**kwargs)
        else:
            raise ValueError("""`config`-keyword is defined among others.
                The `config`-keyword is reserved for passing a config-object directly.
                Please specify kwargs for to be passed to the `Configuration`-object _OR_
                an instance of this `Configuration`-object directly.""")

        _register(self)
        self._sparql_interface = SparqlInterface(self)
        if self.config.auto_fetch_ktypes:
            _get_remote_ktypes(self)

    @_activating
    def __getitem__(self, key: str) -> "KItem":
        """Get KItem from remote DSMS instance."""
        return self._session.kitems.get(key) or _get_kitem(self, key)

    def set_token(self, token: str) -> None:
        """Use a new access token, for example when the token copied from
        the web UI has expired. KItems and other objects loaded with this
        client use the new token right away.

        Args:
            token: access token, with or without the `Bearer ` prefix.
        """
        self.config.token = _as_bearer(token)

    def __delitem__(self, obj) -> None:
        """Stage an KItem, KType or AppConfig for the deletion.
        WARNING: Changes only will take place after executing the `commit`-method
        """
        if isinstance(obj, (KItem, KType, ProcessSchema)) or (
            isinstance(obj, Enum)
            and isinstance(obj.value, (KType, ProcessSchema))
        ):
            self.buffers.deleted.update({str(obj.id): self._own(obj)})
        elif isinstance(obj, AppConfig):
            self.buffers.deleted.update({str(obj.name): self._own(obj)})
        else:
            raise TypeError(
                f"""Object must be of type {KItem}, {AppConfig}, {ProcessSchema} or {KType}.
                Not {type(obj)}. """
            )

    def delete(
        self,
        obj: Union[
            KItem,
            KType,
            AppConfig,
            ProcessSchema,
            List[Union[KItem, KType, AppConfig, ProcessSchema]],
        ],
    ) -> None:
        """Stage an KItem, KType or AppConfig for the deletion.
        WARNING: Changes only will take place after executing the `commit`-method
        """
        if isinstance(obj, list):
            for o in obj:
                self._del(o)
        else:
            self._del(obj)

    def _del(self, obj: Union[KItem, KType, AppConfig]):
        del self[obj]

    def add(
        self,
        obj: Union[
            KItem,
            KType,
            AppConfig,
            ProcessSchema,
            List[Union[KItem, KType, AppConfig, ProcessSchema]],
        ],
    ) -> None:
        """Stage an KItem, KType or AppConfig for the addition.
        WARNING: Changes only will take place after executing the `commit`-method

        Args:
            obj (Union[KItem, KType, AppConfig, List[Union[KItem, KType, AppConfig]]]):
                The object to be added.
        """
        if isinstance(obj, list):
            for o in obj:
                self._add(o)
        else:
            self._add(obj)

    def _add(self, obj: Union[KItem, KType, AppConfig]):
        if isinstance(obj, (KItem, KType)) or (
            isinstance(obj, Enum) and isinstance(obj.value, KType)
        ):
            self.buffers.added.update({str(obj.id): self._own(obj)})
        elif isinstance(obj, AppConfig):
            self.buffers.added.update({str(obj.name): self._own(obj)})
        else:
            raise TypeError(
                f"Object must be of type {KItem}, {AppConfig} or {KType}, not {type(obj)}. "
            )

    def _own(self, obj: Any) -> Any:
        """Bind an object that is added to or deleted from this client to it,
        so that the commit uses this client."""
        target = obj.value if isinstance(obj, Enum) else obj
        if isinstance(target, ClientBoundModel):
            target._bind(self)  # pylint: disable=protected-access
        return obj

    @_activating
    def commit(self) -> None:
        """Commit and empty the buffers of the KItems to the DSMS backend."""
        if len(self.buffers.added) == 0 and len(self.buffers.deleted) == 0:
            warnings.warn(
                "Nothing to commit. No changes have been made to the DSMS instance."
                "If you would like to add&/delete KItems, KTypes or AppConfigs,"
                "please use: `dsms.add(my_object)` or dsms.delete(my_object)`"
                "before running `dsms.commit()`."
            )
        _commit(self.buffers, self)
        self.buffers.clear()

    @_activating
    def search(
        self,
        query: "Optional[str]" = None,
        ktypes: "Optional[List[Union[Enum, KType]]]" = [],
        annotations: "Optional[List[str]]" = [],
        limit: int = 10,
        offset: int = 0,
        allow_fuzzy: "Optional[bool]" = True,
        compact: "Optional[bool]" = False,
        contexts: "Optional[List[str]]" = None,
        attachment_extensions: "Optional[List[str]]" = None,
        visibility: "Optional[Literal['restricted', 'internal', 'public']]" = None,
    ) -> "List[SearchResult]":
        """Search for KItems in the remote backend."""
        return _search(
            self,
            query,
            ktypes,
            annotations,
            limit,
            offset,
            allow_fuzzy,
            compact,
            contexts,
            attachment_extensions,
            visibility,
        )

    @property
    def sparql_interface(self) -> SparqlInterface:
        """Sparql interface of the DSMS instance."""
        return self._sparql_interface

    @property
    @_activating
    def process_schemas(self) -> "Dict[UUID, ProcessSchema]":
        """Process schemas interface of the DSMS instance."""
        return _get_process_schemas(self)

    @property
    @_activating
    def ktypes(self) -> "Enum":
        """Getter for the Enum of the KTypes defined in the DSMS instance."""
        if self._ktypes is None or self.config.always_refetch_ktypes:
            _get_remote_ktypes(self)
        return self._ktypes

    @_activating
    def refresh_ktypes(self) -> None:
        """Refresh the KTypes from the remote backend.

        This method should be called if the KTypes from the remote backend
        have been modified outside of this DSMS instance. It will update the
        local KType Enum with the new KTypes from the remote backend."""
        _get_remote_ktypes(self)

    @ktypes.setter
    def ktypes(self, value: "Enum") -> None:
        """Setter for the ktypes property of the DSMS instance.

        Args:
            value: the Enum object to be set as the ktypes property.
        """
        self._ktypes = value

    @property
    def config(self) -> Configuration:
        """Property returning the DSMS Configuration"""
        return self._config

    @config.setter
    def config(self, value) -> None:
        """Property setter returning the DSMS Configuration"""
        if not isinstance(value, Configuration):
            raise TypeError(
                f"""The passed config-kwarg with value `{value}`
                is not of type `{Configuration}`, but of type {type(value)}."""
            )
        self._config = value
        verify_connection(self)

    @property
    def headers(self) -> Dict[str, Any]:
        """Request headers for authorization"""
        if self.config.token:
            header = {
                "Authorization": f"{self.config.token.get_secret_value()}"
            }
        else:
            header = {}
        return header

    @property
    @_activating
    def kitems(self) -> "KItemListModel":
        """
        **DEPRECATED**

        Return the first 10 KItems from the remote backend.

        .. warning::
            This property is deprecated and only returns the 10 first kitems.
            Please use the `get_kitems`-method instead.

        Returns:
            KItemListModel: The first 10 KItems from the remote backend.
        """
        message = """`kitems`-property is deprecated and only returns the 10 first kitems.
        Please use the `get_kitems`-method instead."""
        warnings.warn(message, DeprecationWarning)
        return _get_kitem_list(self)

    @_activating
    def get_kitems(
        self,
        limit=10,
        offset=0,
        *,
        user_id: Optional[str] = None,
        name: Optional[str] = None,
    ) -> "KItemListModel":
        """
        Get all available KItems from the remote backend.

        Args:
            limit (int): The amount of KItems to be returned. Defaults to 10.
            offset (int): The offset in the list of KItems. Defaults to 0.
            user_id (str, optional): Filter by user ID (keyword only).
            name (str, optional): Filter by KItem name (keyword only).

        """
        return _get_kitem_list(
            self, user_id=user_id, limit=limit, offset=offset, name=name
        )

    @property
    @_activating
    def app_configs(self) -> "List[AppConfig]":
        """Return available app configs in the DSMS"""
        return [
            AppConfig(**app_config)
            for app_config in _get_available_apps_specs(self)
        ]

    @property
    def buffers(self) -> "Buffers":
        """Return buffers of the DSMS session"""
        return self._session.buffers

    @property
    def session(self) -> "Session":
        """Return DSMS session"""
        return self._session

    @property
    @_activating
    def user_groups(self) -> "List[Group]":
        """Return user groups, fetching from the backend on first access.

        Results are cached for the lifetime of this DSMS instance.
        Call refresh_user_groups() to force a re-fetch.
        """
        if self._user_groups is None:
            self._user_groups = _get_user_groups(self)
        return self._user_groups

    @_activating
    def refresh_user_groups(self) -> None:
        """Re-fetch user groups from the backend and update the local cache."""
        self._user_groups = _get_user_groups(self)

    @property
    @_activating
    def users(self) -> "List[User]":
        """Return all users, fetching from the backend on first access.

        Results are cached for the lifetime of this DSMS instance.
        Call refresh_users() to force a re-fetch.
        """
        if self._users is None:
            self._users = _get_user_list(self)
        return self._users

    @_activating
    def refresh_users(self) -> None:
        """Re-fetch users from the backend and update the local cache."""
        self._users = _get_user_list(self)

    @_activating
    def get_user(self, user_id: str) -> "User":
        """Fetch a single user by ID from the backend.

        Args:
            user_id: The unique identifier of the user.

        Returns:
            User object for the given ID.
        """
        return get_user_by_id(self, user_id)

    @_activating
    def get_group_members(self, group_id: str) -> "List[User]":
        """Fetch the members of a group (including subgroup members).

        Args:
            group_id: The unique identifier of the group.

        Returns:
            List of User objects belonging to the group.
        """
        return _get_group_members(self, group_id)

    @_activating
    def create_group(
        self,
        name: str,
        description: str = "",
        parent_id: Optional[str] = None,
    ) -> "Group":
        """Create a new group.

        Args:
            name: Name of the group.
            description: Optional description.
            parent_id: ID of the parent group. If None, creates a top-level group.

        Returns:
            The created Group object.
        """
        from dsms.knowledge.groups import Group  # noqa: F401

        group = _create_group(self, name, description, parent_id)
        self._user_groups = None  # invalidate cache
        return group

    @_activating
    def update_group(
        self,
        group_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> "Group":
        """Update the name or description of an existing group.

        Args:
            group_id: The unique identifier of the group.
            name: New name. Pass None to leave unchanged.
            description: New description. Pass None to leave unchanged.

        Returns:
            The updated Group object.
        """
        from dsms.knowledge.groups import Group  # noqa: F401

        group = _update_group(self, group_id, name, description)
        self._user_groups = None  # invalidate cache
        return group

    @_activating
    def delete_group(self, group_id: str) -> None:
        """Delete a group.

        Args:
            group_id: The unique identifier of the group to delete.
        """
        _delete_group(self, group_id)
        self._user_groups = None  # invalidate cache

    @_activating
    def add_group_member(self, group_id: str, user_id: str) -> None:
        """Add a user to a group.

        Args:
            group_id: The unique identifier of the group.
            user_id: The unique identifier of the user to add.
        """
        _add_group_member(self, group_id, user_id)

    @_activating
    def remove_group_member(self, group_id: str, user_id: str) -> None:
        """Remove a user from a group.
        Args:
            group_id: The unique identifier of the group.
            user_id: The unique identifier of the user to remove.
        """
        _remove_group_member(self, group_id, user_id)

    @_activating
    def get_group_subgroups(self, group_id: str) -> "GroupList":
        """Return the direct child groups of a group.

        Args:
            group_id: The unique identifier of the parent group.

        Returns:
            GroupList of direct child groups.
        """
        return _get_group_subgroups(self, group_id)

    @_activating
    def add_group_to_group(self, parent_id: str, child_id: str) -> None:
        """Link an existing group as a direct child of another group.

        The child group is moved in the hierarchy; its members and any of its
        own subgroups are preserved. Members of the child group are resolved
        recursively when listing the parent group's members.

        Args:
            parent_id: The unique identifier of the parent group.
            child_id: The unique identifier of the group to nest as a child.
        """
        _add_group_to_group(self, parent_id, child_id)
        self._user_groups = None

    @_activating
    def remove_group_from_group(self, parent_id: str, child_id: str) -> None:
        """Detach a child group from its parent and promote it back to top-level.

        Args:
            parent_id: The unique identifier of the parent group.
            child_id: The unique identifier of the child group to detach.
        """
        _remove_group_from_group(self, parent_id, child_id)
        self._user_groups = None

    @_activating
    def get_semantic_schema_data(
        self, kitem_id: str
    ) -> "List[KItemSchemaData]":
        """Fetch the semantic schema data of a KItem from the remote backend.

        Args:
            kitem_id: The unique identifier of the KItem.

        Returns:
            List of KItemSchemaData entries, one per semantic schema.
        """
        from dsms.knowledge.properties.schema_data import KItemSchemaData

        return [
            KItemSchemaData(**entry)
            for entry in _get_schema_data(self, kitem_id)
        ]

    @_activating
    def get_schema_data(self, kitem_id: str) -> "List[KItemSchemaData]":
        """Deprecated alias of :meth:`get_semantic_schema_data` (until 6.0)."""
        warnings.warn(
            "`get_schema_data` is deprecated and will be removed in DSMS SDK "
            "6.0. Use `get_semantic_schema_data` instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.get_semantic_schema_data(kitem_id)

    # ------------------------------------------------------------------
    # KType helpers
    # ------------------------------------------------------------------

    @_activating
    def get_ktypes_by_parent(self, parent_id: str) -> List[KType]:
        """Return KTypes whose extends chain contains parent_id."""
        return [KType(**kt) for kt in _get_ktypes_by_parent(self, parent_id)]

    # ------------------------------------------------------------------
    # KType spec API
    # ------------------------------------------------------------------

    @_activating
    def list_ktypes(self) -> List[KTypeV2]:
        """List all KTypes with their semantic spec."""
        return [KTypeV2(**kt) for kt in _list_ktypes_full(self)]

    @_activating
    def get_ktype(self, ktype_id: str) -> KTypeV2:
        """Fetch a single KType by ID (includes semantic spec)."""
        return KTypeV2(**_get_ktype_full(self, ktype_id))

    @_activating
    def create_ktype(self, request: CreateKTypeRequest) -> KTypeV2:
        """Create a KType."""
        return KTypeV2(
            **_create_ktype(self, request.model_dump(exclude_none=True))
        )

    @_activating
    def update_ktype_spec(
        self, ktype_id: str, payload: KTypeSpecPayload
    ) -> KTypeV2:
        """Partially update a KType spec."""
        return KTypeV2(
            **_update_ktype_spec(
                self, ktype_id, payload.model_dump(exclude_none=True)
            )
        )

    @_activating
    def delete_ktype(self, ktype_id: str) -> None:
        """Delete a KType (blocked if KItems exist)."""
        _delete_ktype_by_id(self, ktype_id)

    @_activating
    def restore_ktype_stash(self, ktype_id: str) -> KTypeV2:
        """Restore the pre-import stash for a KType."""
        return KTypeV2(**_restore_ktype_stash(self, ktype_id))

    @_activating
    def export_ktype(self, ktype_id: str) -> str:
        """Download a KType spec as YAML text."""
        return _export_ktype(self, ktype_id)

    # ------------------------------------------------------------------
    # DSMS archives (see dsms.knowledge.archive)
    # ------------------------------------------------------------------

    @_activating
    def export_kitems(
        self,
        kitem_ids: "Union[str, KItem, List[Union[str, KItem]]]",
        path: "Optional[Union[str, Path]]" = None,
        include_context_members: bool = False,
        include_linked: bool = False,
        timeout: "Optional[float]" = 3600,
    ) -> "Path":
        """Export kitems as a DSMS archive (.dsms.zip) and return its path.

        Args:
            kitem_ids: Kitems or kitem ids to export. You need read access
                to each of them.
            path: Target file, or a directory to save the archive under the
                name chosen by the server. Defaults to the current directory.
            include_context_members: Also export the members of exported
                context kitems, following nested contexts.
            include_linked: Also export kitems linked to the exported ones
                (one hop, both directions).
            timeout: Seconds to wait for the server.

        Kitems added by the include options are left out when you cannot
        read them; a warning lists their ids.
        """
        if not isinstance(kitem_ids, list):
            kitem_ids = [kitem_ids]
        ids = [str(getattr(k, "id", k)) for k in kitem_ids]
        return _export_archive(
            self,
            ids,
            path=path,
            include_context_members=include_context_members,
            include_linked=include_linked,
            timeout=timeout,
        )

    @_activating
    def import_kitems(
        self,
        path: "Union[str, Path]",
        on_conflict: "OnConflict" = "fail",
        dry_run: bool = False,
        timeout: "Optional[float]" = 3600,
    ) -> "ArchiveImportReport":
        """Import a DSMS archive (.dsms.zip).

        The archive is checked as a whole first. If any kitem has an error,
        nothing is written and the returned report has ``ok=False``;
        ``report.all_errors`` lists the reasons.

        Args:
            path: The archive file.
            on_conflict: What to do with kitems whose id already exists:
                ``"fail"`` the import, ``"skip"`` them, or ``"replace"`` them
                completely (needs the OWNER role on them).
            dry_run: Only check the archive and report what would happen.
            timeout: Seconds to wait for the server.

        New kitems are owned by you. Replaced kitems keep their current
        access rights and visibility.
        """
        from dsms.knowledge.archive import ArchiveImportReport

        return ArchiveImportReport(
            **_import_archive(
                self,
                path,
                on_conflict=on_conflict,
                dry_run=dry_run,
                timeout=timeout,
            )
        )

    @_activating
    def get_ktype_spec(self, ktype_id: str) -> Optional[KTypeSpec]:
        """Return the KTypeSpec for a KType, or None if no spec is set."""
        return self.get_ktype(ktype_id).spec

    def get_schema_file(
        self, url: str, file_name: Optional[str] = None
    ) -> str:
        """Return the text of a semantic schema file, read through DSMS.

        Args:
            url: URL of a schema file as listed in a KType's semantic
                schemas, e.g. ``spec.resolved_semantic_schemas[0].url``.
            file_name: Read this file from the same ``specs/`` folder
                instead, e.g. ``"schema.simplified.json"``.

        The knowledge-type service of this DSMS instance reads the file, also
        from private schema repositories, so the caller needs no access to the
        repository host (an app in a cluster that may only reach DSMS, for
        example). DSMS versions without that service fetch it directly.

        Raises:
            ValueError: If *file_name* is not a plain file name.
            requests.HTTPError: If the file cannot be read.
        """
        # Imported here: the semantics module is not needed to connect.
        from dsms.knowledge.semantics import _get_schema_file, _specs_file_url

        if file_name is not None:
            url = _specs_file_url(url, file_name)
        return _get_schema_file(url, self)

    @classmethod
    def __get_pydantic_core_schema__(cls):
        """Get validator of the DSMS-object."""
        yield verify_connection


def verify_connection(dsms: DSMS) -> None:
    """Check if DSMS is valid."""
    if not isinstance(dsms, DSMS):
        raise TypeError(f"""The passed object for the dsms-connection
                is not of type {DSMS}.""")
    if dsms.config.ping_backend:
        try:
            response = _ping_backend(dsms)
            if not response.ok:
                raise ConnectionError(
                    f"""Host with `{dsms.config.host_url}`
                    gave a response with status code `{response.status_code}`"""
                )
        except Exception as excep:
            raise ConnectionError(
                f"Invalid DSMS instance: `{dsms.config.host_url}`"
            ) from excep
    return dsms
