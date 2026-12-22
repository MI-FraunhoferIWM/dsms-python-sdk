"""DSMS knowledge utilities"""

import base64
import io
import logging
import random
import re
import string
import time
import warnings
from contextlib import contextmanager
from contextvars import ContextVar
from enum import Enum
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Iterator,
    List,
    Literal,
    Optional,
    Union,
)
from uuid import UUID

import oyaml as yaml
import pandas as pd
import segno
from PIL import Image
from requests import Response

from dsms.core.logging import handler  # isort:skip

from dsms.core.utils import (  # isort:skip
    _error_text,
    _name_to_camel,
    _perform_request,
)

from dsms.knowledge.search import SearchResult, KItemListModel  # isort:skip^

from dsms.core.session import active_dsms  # isort:skip

if TYPE_CHECKING:
    from dsms import DSMS
    from dsms.apps import AppConfig
    from dsms.core.session import Buffers
    from dsms.knowledge import KItem, KType, ProcessSchema
    from dsms.knowledge.groups import User
    from dsms.knowledge.properties import Attachment
    from dsms.knowledge.properties.access import KItemAccessProperties

logger = logging.getLogger(__name__)
logger.addHandler(handler)
logger.propagate = False

# Set while KItems are built from data stored in DSMS. Their custom
# properties may not fit a form that changed since, and must load anyway.
_from_backend: "ContextVar[bool]" = ContextVar(
    "dsms_from_backend", default=False
)


@contextmanager
def _loading_from_backend() -> "Iterator[None]":
    """Mark KItems built inside the block as data stored in DSMS."""
    token = _from_backend.set(True)
    try:
        yield
    finally:
        _from_backend.reset(token)


def _is_loading_from_backend() -> bool:
    return _from_backend.get()


FIELDTYPE_TO_XSD = {
    "Text": "string",
    "Number": "float",
    "Slider": "float",
    "Textarea": "string",
    "Radio": "string",
    "Select": "string",
    "File": "string",
    "Checkbox": "bool",
    "Knowledge item": "anyURI",
    "VocabularyTerm": "anyURI",
    "Vocabulary select": "anyURI",
}


def map_fieldtype_to_xsd(fieldtype):
    """
    Maps the fieldtype to an XSD type.

    Args:
        fieldtype (str): The fieldtype to map.

    Returns:
        str: The XSD type.
    """
    return FIELDTYPE_TO_XSD.get(fieldtype, "string")


def _is_number(value):
    try:
        float(value)
        return True
    except Exception:
        return False


def print_model(self, key, exclude_extra: set = set()) -> str:
    """Pretty print the ktype fields"""
    dumped = dump_model(self, exclude_extra)
    return yaml.dump({key: dumped})


def dump_model(self, exclude_extra: set = set()) -> Dict[str, Any]:
    """
    Dump the model fields into a dictionary format with optional exclusions.

    This method converts the model's fields into a dictionary while allowing
    specific fields to be excluded. UUID fields are converted to string
    representation.

    Args:
        exclude_extra (set): Additional fields to exclude from the dump.

    Returns:
        Dict[str, Any]: A dictionary of the model fields with specified exclusions.
    """
    exclude = self.model_config.get("exclude", set()) | exclude_extra
    return self.model_dump(
        exclude_none=True, exclude_unset=True, exclude=exclude, mode="python"
    )


def print_ktype(self) -> str:
    """Pretty print the ktype fields"""
    return print_model(self, "ktype")


def _get_remote_ktypes(dsms: "DSMS") -> Enum:
    """Get the KTypes from the remote backend"""
    from dsms import (  # isort:skip
        KType,
    )

    response = _perform_request(dsms, "api/knowledge-type/", "get")
    if not response.ok:
        raise ConnectionError(
            f"Something went wrong fetching the remote ktypes: {response.text}"
        )

    dsms.session.ktypes = {
        ktype["id"]: KType(**ktype) for ktype in response.json()
    }

    ktypes = Enum(
        "KTypes",
        {
            _name_to_camel(key): value
            for key, value in dsms.session.ktypes.items()
        },
    )

    def custom_getattr(self, name) -> None:
        """
        Custom getattr method for the Enum of KTypes.

        When a KType field is accessed, first check if the field is an attribute of the
        underlying KType object (self.value). If it is, return that.
        Otherwise, call the super method to access the Enum field.

        This is needed because the Enum object is not a KType object, but has all the same
        fields. This allows us to access the fields of the KType object as if it were an
        Enum.
        """
        if hasattr(self.value, name):
            return getattr(self.value, name)
        return super(ktypes, self).__getattr__(name)

    def custom_setattr(self, name, value) -> None:
        """
        Custom setattr method for the Enum of KTypes.

        When a KType field is set, first check if the field is an attribute of the
        underlying KType object (self.value). If it is, set that.
        Otherwise, call the super method to set the Enum field.

        This is needed because the Enum object is not a KType object, but has all the same
        fields. This allows us to set the fields of the KType object as if it were an
        Enum.
        """

        if hasattr(self.value, name):
            setattr(self.value, name, value)
        else:
            super(ktypes, self).__setattr__(name, value)

    # Attach methods to the dynamically created Enum class
    setattr(ktypes, "__getattr__", custom_getattr)
    setattr(ktypes, "__setattr__", custom_setattr)
    setattr(ktypes, "__str__", print_ktype)
    setattr(ktypes, "__repr__", print_ktype)

    logger.debug("Got the following ktypes from backend: `%s`.", list(ktypes))
    dsms.ktypes = ktypes


def _create_new_ktype(ktype: "KType") -> None:
    """Create a new KType in the remote backend"""
    body = {
        "name": ktype.name,
        "id": str(ktype.id),
    }
    logger.debug("Create new KType with body: %s", body)
    response = _perform_request(
        ktype.dsms, "api/knowledge-type/", "post", json=body
    )
    if not response.ok:
        raise ValueError(
            f"KType with id `{ktype.id}` could not be created in DSMS: "
            f"{_error_text(response)}"
        )


def _get_ktype(
    dsms: "DSMS",
    ktype_id: str,
    as_json=False,
    raise_error=True,
) -> "Union[KType, Dict[str, Any]]":
    """Get the KType for an instance with a certain ID from remote backend"""
    from dsms import KType

    ktype = None

    response = _perform_request(dsms, f"api/knowledge-type/{ktype_id}", "get")
    if response.status_code == 404 and raise_error:
        raise ValueError(f"""KType with the id `{ktype_id}` does not exist in
            DSMS-instance `{dsms.config.host_url}`""")
    if not response.ok and raise_error:
        raise ValueError(
            f"""An error occured fetching the KType with id `{ktype_id}`:
            `{response.text}`"""
        )
    if response.ok:
        body = response.json()
        if as_json:
            ktype = body
        else:
            ktype = KType(**body)
    return ktype


def _update_ktype(dsms: "DSMS", ktype: "KType") -> Response:
    """Update a KType in the remote backend."""
    payload = ktype.model_dump(
        exclude_none=True,
        by_alias=True,
        exclude={
            "created_at",
            "updated_at",
            "process_schema",
        },
    )
    logger.debug("Update KType for `%s` with body: %s", ktype.id, payload)
    response = _perform_request(
        dsms, f"api/knowledge-type/{ktype.id}", "put", json=payload
    )
    if not response.ok:
        raise ValueError(
            f"KType with id `{ktype.id}` could not be updated in DSMS: "
            f"{_error_text(response)}"
        )

    return response


def _delete_ktype(ktype: "KType") -> None:
    """Delete a KType in the remote backend"""

    logger.debug("Delete KType with id: %s", ktype.id)
    response = _perform_request(
        ktype.dsms, f"api/knowledge-type/{ktype.id}", "delete"
    )
    if not response.ok:
        raise ValueError(
            f"KItem with uuid `{ktype.id}` could not be deleted from DSMS: `{response.text}`"
        )
    _get_remote_ktypes(ktype.dsms)


def _get_kitem_list(
    dsms: "DSMS",
    user_id: Optional[str] = None,
    limit=10,
    offset=0,
    name: Optional[str] = None,
) -> "KItemListModel":
    """Get all available KItems from the remote backend."""
    params = {"user_id": user_id, "limit": limit, "offset": offset}
    if name is not None:
        params["name"] = name
    response = _perform_request(
        dsms,
        "api/knowledge/kitems",
        "get",
        params=params,
    )
    if not response.ok:
        raise ValueError(
            f"Something went wrong fetching the available kitems: {response.text}"
        )
    payload = response.json()
    kitems = {
        "kitems": [_kitem_from_backend(kitem) for kitem in payload["kitems"]],
        "total_count": payload["total_count"],
    }
    return KItemListModel(**kitems)


def _kitem_exists(dsms: "DSMS", kitem: Union[str, UUID, "KItem"]) -> bool:
    """Check whether the KItem exists in the remote backend"""
    if not isinstance(kitem, (str, UUID)):
        route = f"api/knowledge/kitems/{kitem.id}"
    else:
        route = f"api/knowledge/kitems/{kitem}"
    response = _perform_request(dsms, route, "get")
    return response.ok


def _get_kitem(
    dsms: "DSMS", uuid: Union[str, UUID], as_json=False, raise_error=True
) -> "Optional[Union[Dict[str, Any], KItem]]":
    """Get the KItem for a instance with a certain ID from remote backend"""
    kitem = None

    response = _perform_request(dsms, f"api/knowledge/kitems/{uuid}", "get")
    if response.status_code == 404 and raise_error:
        raise ValueError(f"""KItem with uuid `{uuid}` does not exist in
            DSMS-instance `{dsms.config.host_url}`""")
    if not response.ok and raise_error:
        raise ValueError(
            f"""An error occured fetching the KItem with uuid `{uuid}`:
            `{response.text}`"""
        )
    if response.ok:
        payload = response.json()
        if as_json:
            kitem = payload
        else:
            kitem = _kitem_from_backend(payload)
    return kitem


def _kitem_from_backend(payload: "Dict[str, Any]") -> "KItem":
    """KItem from data stored in DSMS"""
    from dsms import KItem

    with _loading_from_backend():
        return KItem(**payload)


def _create_new_kitem(kitem: "KItem") -> "Dict[str, Any]":
    """Create a new KItem in the remote backend"""
    payload = {
        "name": kitem.name,
        "id": str(kitem.id),
        "slug": kitem.slug,
        "ktype_id": kitem.ktype.id,
    }
    if kitem.access_properties is not None:
        access = kitem.access_properties.model_dump(mode="json")
        payload["visibility"] = access.pop("visibility", "restricted")
        payload["access_properties"] = access
    if kitem.dsms.config.uses_service_account:
        warnings.warn(
            "This DSMS client is authenticated with a service account "
            "(client ID and secret), so the service account will own the new "
            f"KItem `{kitem.name}`, not a person. Pass a user's token or "
            "user name and password to create KItems in a person's name."
        )
    logger.debug("Create new KItem with payload: %s", payload)
    response = _perform_request(
        kitem.dsms, "api/knowledge/kitems", "post", json=payload
    )
    if not response.ok:
        raise ValueError(
            f"KItem with uuid `{kitem.id}` could not be created in DSMS: {response.text}`"
        )
    return response.json()


def _update_kitem(new_kitem: "KItem", old_kitem: "Dict[str, Any]") -> Response:
    """Update a KItem in the remote backend."""
    differences = _get_kitems_diffs(old_kitem, new_kitem)
    payload = new_kitem.model_dump(
        exclude={
            "authors",
            "avatar",
            "annotations",
            "linked_kitems",
            "updated_at",
            "rdf_exists",
            "in_backend",
            "avatar_exists",
            "ktype_id",
            "attachments",
            "id",
            "apps",
            "created_at",
            "dataframe",
            "access_url",
            "contexts",
            "semantic_schema_data",
            # decided by _get_kitems_diffs: grants only when they changed
            "access_properties",
        },
        exclude_defaults=True,
        mode="json",
    )
    # exclude_defaults leaves out a list that was emptied, since its default
    # is [], and the backend would keep the old entries: send it explicitly.
    for name in ("affiliations", "contacts", "external_links"):
        if (
            name not in payload
            and not getattr(new_kitem, name)
            and old_kitem.get(name)
        ):
            payload[name] = []
    payload.update(
        **differences,
    )
    logger.debug(
        "Update KItem for `%s` with payload: %s", new_kitem.id, payload
    )
    response = _perform_request(
        new_kitem.dsms,
        f"api/knowledge/kitems/{new_kitem.id}",
        "put",
        json=payload,
    )
    if not response.ok:
        raise ValueError(
            f"KItem with uuid `{new_kitem.id}` could not be updated in DSMS: {response.text}`"
        )
    return response


def _delete_kitem(kitem: "KItem") -> None:
    """Delete a KItem in the remote backend"""
    logger.debug("Delete KItem with id: %s", kitem.id)
    response = _perform_request(
        kitem.dsms, f"api/knowledge/kitems/{kitem.id}", "delete"
    )
    if not response.ok:
        raise ValueError(
            f"KItem with uuid `{kitem.id}` could not be deleted from DSMS: `{response.text}`"
        )


def _update_attachments(
    new_kitem: "KItem", old_kitem: "Dict[str, Any]"
) -> None:
    """Update attachments of the KItem."""
    differences = _get_attachment_diffs(old_kitem, new_kitem)
    logger.debug(
        "Found differences in attachments for kitem with id `%s`: %s",
        new_kitem.id,
        differences,
    )
    for upload in differences["add"]:
        _upload_attachments(new_kitem, upload)
    for remove in differences["remove"]:
        _delete_attachments(new_kitem, remove)


def _upload_attachments(kitem: "KItem", attachment: "Attachment") -> None:
    """Upload the attachments of the KItem"""
    path = Path(attachment.name)

    if path.is_file() and not attachment.content:
        if not path.exists():
            raise FileNotFoundError(f"File {path} does not exist.")

        with open(path, mode="rb") as file:
            upload_file = {"dataFile": file}
            response = _perform_request(
                kitem.dsms,
                f"api/knowledge/attachments/{kitem.id}",
                "put",
                files=upload_file,
            )
        if not response.ok:
            raise RuntimeError(
                f"Could not upload attachment `{path}`: {response.text}"
            )
    elif not path.is_file() and attachment.content:
        if isinstance(attachment.content, str):
            file = io.StringIO(attachment.content)
        elif isinstance(attachment.content, bytes):
            file = io.BytesIO(attachment.content)
        else:
            raise TypeError(f"""Invalid content type of attachment with name
                `{attachment.name}`: {type(attachment.content)}""")
        file.name = attachment.name
        upload_file = {"dataFile": file}
        response = _perform_request(
            kitem.dsms,
            f"api/knowledge/attachments/{kitem.id}",
            "put",
            files=upload_file,
        )
        if not response.ok:
            raise RuntimeError(
                f"Could not upload attachment `{path}`: {response.text}"
            )
    else:
        raise RuntimeError(
            f"""Invalid file path, attachment name or attachment content:
            name={attachment.name},content={attachment.content}"""
        )


def _delete_attachments(kitem: "KItem", file_name: str) -> None:
    """Delete attachment from KItem"""
    url = f"api/knowledge/attachments/{kitem.id}/{file_name}"
    response = _perform_request(kitem.dsms, url, "delete")
    if not response.ok:
        raise RuntimeError(
            f"Could not delete attachment `{file_name}`: {response.text}"
        )


def _get_attachment(
    dsms: "DSMS", kitem_id: "KItem", file_name: str, as_bytes: bool
) -> Union[str, bytes]:
    """Download attachment from KItem"""
    url = f"api/knowledge/attachments/{kitem_id}/{file_name}"
    response = _perform_request(dsms, url, "get")
    if not response.ok:
        raise RuntimeError(
            f"Download for attachment `{file_name}` was not successful: {response.text}"
        )
    if not as_bytes:
        content = response.text
    else:
        content = response.content
    return content


def _get_apps_diff(
    old_kitem: "Dict[str, Any]", new_kitem: "KItem"
) -> "Dict[str, List[Dict[str, Any]]]":
    """Get differences in kitem apps from previous KItem state"""
    differences = {}
    exclude = {"id", "kitem_app_id"}
    old_apps = [
        {key: value for key, value in old.items() if key not in exclude}
        for old in old_kitem.get("apps")
    ]
    new_apps = [new.model_dump() for new in new_kitem.apps]
    differences["kitem_apps_to_update"] = [
        attr for attr in new_apps if attr not in old_apps
    ]
    differences["kitem_apps_to_remove"] = [
        attr for attr in old_apps if attr not in new_apps
    ]
    logger.debug("Found differences in KItem apps: %s", differences)
    return differences


def _get_linked_diffs(
    old_kitem: "Dict[str, Any]", new_kitem: "KItem"
) -> "Dict[str, List[Dict[str, UUID]]]":
    """Get differences in linked kitem from previous KItem state"""

    differences = {}
    old_linked = [
        {
            "id": old["kitem"].get("id"),
            "label": old["label"],
            "iri": old["iri"],
            "is_incoming": old["is_incoming"],
        }
        for old in old_kitem.get("linked_kitems")
    ]
    new_linked = [
        {
            "id": str(new_kitem.kitem.id),
            "label": new_kitem.label,
            "iri": new_kitem.iri,
            "is_incoming": new_kitem.is_incoming,
        }
        for new_kitem in new_kitem.linked_kitems
    ]

    differences["kitems_to_link"] = []
    for attr in new_linked:
        if attr not in old_linked:
            if attr["is_incoming"] is True:
                warnings.warn(
                    f"""KItem with id {new_kitem.id} linked with relation
                    `{attr["iri"]}` to KItem with {attr["id"]}
                    is a new link, marked as `incoming`.
                    Incoming links will be ignored during commit.
                    Please add the link at the source KItem with id {attr["id"]}"""
                )
            else:
                differences["kitems_to_link"].append(attr)
    differences["kitems_to_unlink"] = []
    for attr in old_linked:
        if attr not in new_linked:
            if attr["is_incoming"] is True:
                warnings.warn(
                    f"""KItem with id {new_kitem.id} linked with relation
                    `{attr["iri"]}` to KItem with {attr["id"]}
                    is an existing link, marked as `incoming` and scheduled to be unlinked.
                    Incoming links will be ignored during commit.
                    Please edit the link at the source KItem with id {attr["id"]}"""
                )
            else:
                differences["kitems_to_unlink"].append(attr)
    logger.debug("Found differences in linked KItems: %s", differences)

    return differences


def _get_attachment_diffs(kitem_old: "Dict[str, Any]", kitem_new: "KItem"):
    """Check which attachments should be removed and which should be added."""
    old_attachments = [
        attachment.get("name")
        for attachment in kitem_old.get("attachments")
        if attachment.get("name")
    ]
    return {
        "remove": [
            attachment
            for attachment in old_attachments
            if attachment not in kitem_new.attachments.by_name
        ],
        "add": [
            attachment
            for name, attachment in kitem_new.attachments.by_name.items()
            if name not in old_attachments or attachment.content
        ],
    }


def _grant_set(grants: "Optional[List[Dict[str, Any]]]") -> set:
    """Grants as comparable (id, type, role) tuples, ignoring their order."""
    return {
        (g.get("id"), g.get("type"), str(g.get("role")).lower())
        for g in grants or []
    }


def _access_changes(
    old_access: "Dict[str, Any]", new_access: "KItemAccessProperties"
) -> "Dict[str, Any]":
    """The access fields that differ from the stored ones, as JSON.

    Only fields that were set count, so a fresh `KItemAccessProperties` with
    just a visibility doesn't send an empty grant list (which the backend
    would treat as "remove all grants"). Grants appended in place to such an
    object aren't marked as set, so non-empty grants always count.
    """
    new = new_access.model_dump(mode="json", exclude_unset=True)
    if "grants" not in new and new_access.grants:
        new["grants"] = new_access.model_dump(mode="json", include={"grants"})[
            "grants"
        ]
    changes = {}
    if "visibility" in new and new["visibility"] != old_access.get(
        "visibility"
    ):
        changes["visibility"] = new["visibility"]
    if "grants" in new and _grant_set(new["grants"]) != _grant_set(
        old_access.get("grants")
    ):
        changes["grants"] = new["grants"]
    return changes


def _get_kitems_diffs(kitem_old: "Dict[str, Any]", kitem_new: "KItem"):
    """Get the differences in the attributes between two kitems"""
    differences = {}
    attributes = [
        ("annotations", ("annotations", "link", "unlink")),
    ]
    to_compare = kitem_new.model_dump(include={"annotations", "contexts"})
    for name, terms in attributes:
        to_add_name = terms[0] + "_to_" + terms[1]
        to_remove_name = terms[0] + "_to_" + terms[2]
        old_attr = kitem_old.get(name, [])
        new_attr = to_compare.get(name, [])
        differences[to_add_name] = [
            attr for attr in new_attr if attr not in old_attr
        ]
        differences[to_remove_name] = [
            attr for attr in old_attr if attr not in new_attr
        ]
    logger.debug(
        "Found differences between new and old KItem: %s", differences
    )
    # linked kitems need special treatment since the linked target
    # kitems also might differ in their new properties in some cases.
    linked_kitems = _get_linked_diffs(kitem_old, kitem_new)
    # contexts
    context_kitems = _get_kitem_contexts(kitem_old, kitem_new)
    # same holds for kitem apps
    apps = _get_apps_diff(kitem_old, kitem_new)
    # Access: visibility is a top-level field of the backend update model, and
    # sending grants replaces all of them (which needs the manage permission),
    # so each is sent only when it actually changed.
    if kitem_new.access_properties is not None:
        access_changes = _access_changes(
            kitem_old.get("access_properties") or {},
            kitem_new.access_properties,
        )
        if "visibility" in access_changes:
            differences["visibility"] = access_changes.pop("visibility")
        if access_changes:
            differences["access_properties"] = access_changes
    # merge with previously found differences
    differences.update(**linked_kitems, **apps, **context_kitems)
    return differences


def _get_kitem_contexts(
    old_kitem: "Dict[str, Any]", kitem_new: "KItem"
) -> "Dict[str, list[str]]":
    """Get KItem contexts"""

    differences = {}
    old_contexts = [old.get("id") for old in old_kitem.get("contexts", [])]
    new_contexts = [str(new_kitem.id) for new_kitem in kitem_new.contexts]

    differences["contexts_to_add_in"] = [
        attr for attr in new_contexts if attr not in old_contexts
    ]
    differences["contexts_to_remove_from"] = [
        attr for attr in old_contexts if attr not in new_contexts
    ]
    logger.debug("Found differences in Context KItems: %s", differences)

    return differences


def _commit(buffers: "Buffers", dsms: "Optional[DSMS]" = None) -> None:
    """Commit the buffers for the
    created, updated and deleted buffers.

    `dsms` is the client that commits; defaults to the active client."""
    from dsms import AppConfig, KItem, KType, ProcessSchema

    dsms = dsms or active_dsms()

    logger.debug("Committing KItems in buffers. Current buffers:")
    logger.debug("Current Added-buffer: %s", buffers.added)
    logger.debug("Current Deleted-buffer: %s", buffers.deleted)
    had_ktypes = False
    for obj in buffers.added.values():
        if isinstance(obj, KItem):
            old_kitem = _get_kitem(
                obj.dsms, obj.id, as_json=True, raise_error=False
            )

            if not old_kitem and not _slug_is_available(
                obj.dsms, obj.ktype_id, obj.slug
            ):
                raise ValueError(f"Slug for `{obj.slug}` is already taken.")
            if not old_kitem:
                old_kitem = _create_new_kitem(obj)
            if isinstance(obj.dataframe, pd.DataFrame):
                logger.debug(
                    "New KItem data has `pd.DataFrame`. Will push as dataframe."
                )
                _update_dataframe(obj.dsms, obj.id, obj.dataframe)
                obj.dataframe = [
                    {"id": obj.id, **column}
                    for column in _inspect_dataframe(obj.dsms, obj.id)
                ]
            elif isinstance(obj.dataframe, type(None)) and _inspect_dataframe(
                obj.dsms, obj.id
            ):
                _delete_dataframe(obj.id)
            _update_kitem(obj, old_kitem)
            _update_attachments(obj, old_kitem)
            if obj.semantic_schema_data is not None:
                _update_schema_data(obj, old_kitem)
            if obj.avatar.file or obj.avatar.encode_qr:
                _commit_avatar(obj)
        elif isinstance(obj, KType) or (
            isinstance(obj, Enum) and isinstance(obj.value, KType)
        ):
            if obj.process_schema:
                if obj.process_schema_id not in obj.dsms.process_schemas:
                    _create_process_schema(obj.dsms, obj.process_schema)
                else:
                    _update_process_schema(obj.dsms, obj.process_schema)
            old_ktype = _get_ktype(
                obj.dsms, obj.id, as_json=True, raise_error=False
            )
            if not old_ktype:
                _create_new_ktype(obj)
            _update_ktype(obj.dsms, obj)
            had_ktypes = True

        elif isinstance(obj, AppConfig):
            _create_or_update_app_spec(obj, overwrite=True)
        elif isinstance(obj, ProcessSchema):
            if obj.id not in obj.dsms.process_schemas:
                _create_process_schema(obj.dsms, obj)
            else:
                _update_process_schema(obj.dsms, obj)

        else:
            raise TypeError(
                f"Object `{obj}` of type {type(obj)} cannot be committed."
            )
        if dsms.config.auto_refresh:
            obj.refresh()
    for obj in buffers.deleted.values():
        if isinstance(obj, KItem):
            _delete_dataframe(obj)
            _delete_kitem(obj)
        elif isinstance(obj, AppConfig):
            _delete_app_spec(obj)
        elif isinstance(obj, KType) or (
            isinstance(obj, Enum) and isinstance(obj.value, KType)
        ):
            _delete_ktype(obj)
            had_ktypes = True
        elif isinstance(obj, ProcessSchema):
            _delete_process_schema(obj)
        else:
            raise TypeError(
                f"Object `{obj}` of type {type(obj)} cannot be committed or deleted."
            )
    if dsms.config.auto_refresh and had_ktypes:
        dsms.refresh_ktypes()
    logger.debug("Committing successful, clearing buffers.")


def _create_process_schema(
    dsms: "DSMS", process_schema: "ProcessSchema"
) -> None:
    """Create a new process schema in the remote backend"""

    response = _perform_request(
        dsms,
        "api/knowledge-type/process-schemas/",
        "post",
        json=process_schema.model_dump(
            include={"id", "name", "spec"}, by_alias=True
        ),
    )
    if not response.ok:
        raise ConnectionError(
            f"Failed to create process schema: {response.text}"
        )
    for key, value in response.json().items():
        setattr(process_schema, key, value)


def _refresh_kitem(kitem: "KItem") -> None:
    """Refresh the KItem"""
    # note: in order propperly refresh the same item, we need to fetch the data
    # from the backend and then revalidate it. However, this leads to the fact
    # that a new Python-variable would be created for the same KItem instance and the
    # old variable becomes obsolete. This is somewhat unintuitive for the user.
    # Hence, we just set the attributes of the validated new instance to the old instance
    # which is already in our memory. This is somewhat hacky since you will need to
    # validate twice. However, if the iterate over the `refreshed` instance directly,
    # the pydantic `AliasChoises` are not taken into consideration. Which means that
    # e.g. our field `apps` cannot be refreshed and we will receive an error, that
    # `kitem_apps` (how the field in the backend is called) is not part of the instance,
    # because the pydantic aliases are only regarded during the model instanciation, not
    # during attribute-assignment.
    refreshed = _get_kitem(kitem.dsms, kitem.id, as_json=True)
    with _loading_from_backend():
        validated = kitem.model_validate(refreshed)
        for key, value in validated:
            logger.debug(
                "Set updated property `%s` for KType with id `%s` after commiting: %s",
                key,
                kitem.id,
                value,
            )
            setattr(kitem, key, value)
    dataframe = _inspect_dataframe(kitem.dsms, kitem.id)
    if dataframe:
        kitem.dataframe = [{"id": kitem.id, **column} for column in dataframe]


def _get_ktypes_by_parent(
    dsms: "DSMS", parent_id: str
) -> List[Dict[str, Any]]:
    """Return KTypes whose spec.extends chain contains parent_id."""
    response = _perform_request(
        dsms, "api/knowledge-type/", "get", params={"parent": parent_id}
    )
    if not response.ok:
        raise ValueError(
            f"Failed to fetch ktypes by parent `{parent_id}`: {response.text}"
        )
    return response.json()


# ---------------------------------------------------------------------------
# KType utilities  (api/knowledge-type/…)
# ---------------------------------------------------------------------------

_KTYPE_BASE = "api/knowledge-type"


def _list_ktypes_full(dsms: "DSMS") -> List[Dict[str, Any]]:
    """GET /api/knowledge-type/ — list all KTypes with spec."""
    response = _perform_request(dsms, f"{_KTYPE_BASE}/", "get")
    if not response.ok:
        raise ValueError(f"Failed to list ktypes: {_error_text(response)}")
    return response.json()


def _get_ktype_full(dsms: "DSMS", ktype_id: str) -> Dict[str, Any]:
    """GET /api/knowledge-type/{ktype_id} — fetch a single KType with spec."""
    response = _perform_request(dsms, f"{_KTYPE_BASE}/{ktype_id}", "get")
    if not response.ok:
        raise ValueError(
            f"Failed to fetch ktype `{ktype_id}`: {_error_text(response)}"
        )
    return response.json()


def _create_ktype(dsms: "DSMS", payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST /api/knowledge-type/ — create a KType."""
    response = _perform_request(dsms, f"{_KTYPE_BASE}/", "post", json=payload)
    if not response.ok:
        raise ValueError(f"Failed to create ktype: {_error_text(response)}")
    return response.json()


def _update_ktype_spec(
    dsms: "DSMS", ktype_id: str, payload: Dict[str, Any]
) -> Dict[str, Any]:
    """PUT /api/knowledge-type/{ktype_id} — partial spec update."""
    response = _perform_request(
        dsms, f"{_KTYPE_BASE}/{ktype_id}", "put", json=payload
    )
    if not response.ok:
        raise ValueError(
            f"Failed to update ktype `{ktype_id}`: {_error_text(response)}"
        )
    return response.json()


def _delete_ktype_by_id(dsms: "DSMS", ktype_id: str) -> None:
    """DELETE /api/knowledge-type/{ktype_id} — delete a KType by ID."""
    response = _perform_request(dsms, f"{_KTYPE_BASE}/{ktype_id}", "delete")
    if not response.ok:
        raise ValueError(
            f"Failed to delete ktype `{ktype_id}`: {_error_text(response)}"
        )


def _restore_ktype_stash(dsms: "DSMS", ktype_id: str) -> Dict[str, Any]:
    """POST /api/knowledge-type/{ktype_id}/restore-stash — restore pre-import stash."""
    response = _perform_request(
        dsms, f"{_KTYPE_BASE}/{ktype_id}/restore-stash", "post"
    )
    if not response.ok:
        raise ValueError(
            f"Failed to restore stash for ktype `{ktype_id}`: {_error_text(response)}"
        )
    return response.json()


def _export_ktype(dsms: "DSMS", ktype_id: str) -> str:
    """GET /api/knowledge-type/{ktype_id}/export — download ktype.yaml as text."""
    response = _perform_request(
        dsms, f"{_KTYPE_BASE}/{ktype_id}/export", "get"
    )
    if not response.ok:
        raise ValueError(
            f"Failed to export ktype `{ktype_id}`: {_error_text(response)}"
        )
    return response.text


def _refresh_ktype(ktype: "KType") -> None:
    """Refresh the KType from the backend."""
    fetched = type(ktype).model_validate(
        _get_ktype(ktype.dsms, ktype.id, as_json=True)
    )
    # only the model's fields: the API returns keys (e.g. `spec`) that plain
    # KType doesn't have, and setting those raises
    for key in type(ktype).model_fields:
        value = getattr(fetched, key)
        logger.debug(
            "Set updated property `%s` for KType with id `%s` after commiting: %s",
            key,
            ktype.id,
            value,
        )
        setattr(ktype, key, value)


def _split_iri(iri: str) -> List[str]:
    if "#" in iri:
        namspace, name = iri.rsplit("#", 1)
    else:
        namspace, name = iri.rsplit("/", 1)
    return namspace, name


def _make_annotation_schema(iri: str) -> Dict[str, Any]:
    namespace, label = _split_iri(iri)
    return {"namespace": namespace, "label": label, "iri": iri}


def _search(
    dsms: "DSMS",
    query: Optional[str] = None,
    ktypes: "Optional[Union[List[Union[Enum, KType]], Union[Enum,KType]]]" = [],
    annotations: "Optional[List[str]]" = [],
    limit: "Optional[int]" = 10,
    offset: "Optional[int]" = 0,
    allow_fuzzy: "Optional[bool]" = True,
    compact: "Optional[bool]" = False,
    contexts: "Optional[List[str]]" = None,
    attachment_extensions: "Optional[List[str]]" = None,
    visibility: Optional[Literal["restricted", "internal", "public"]] = None,
) -> "List[SearchResult]":
    """Search for KItems in the remote backend"""
    from dsms import KItemCompactedModel

    if not isinstance(ktypes, list):
        ktypes = [ktypes]

    payload = {
        "search_term": query or "",
        "ktypes": [ktype.value.id for ktype in ktypes],
        "annotations": [_make_annotation_schema(iri) for iri in annotations],
        "limit": limit,
        "offset": offset,
        "compact": compact,
    }
    if contexts is not None:
        payload["contexts"] = contexts
    if visibility is not None:
        payload["visibility"] = visibility
    params = {"allow_fuzzy": allow_fuzzy}
    if attachment_extensions is not None:
        params["attachment_extensions"] = attachment_extensions
    response = _perform_request(
        dsms,
        "api/knowledge/kitems/search",
        "post",
        json=payload,
        params=params,
    )
    if not response.ok:
        raise RuntimeError(
            f"Search could not be executed successfully: {response.text}`"
        )
    try:
        dumped = response.json()
    except Exception as excep:
        raise RuntimeError(
            f"""Something went wrong while searching for KItems: {response.text}"""
        ) from excep
    return SearchResult(
        hits=[
            {
                "kitem": (
                    KItemCompactedModel(**item.get("kitem"))
                    if compact
                    else _kitem_from_backend(item.get("kitem"))
                ),
                "fuzzy": item.get("fuzzy"),
            }
            for item in dumped.get("hits")
        ],
        total_count=dumped.get("total_count"),
    )


def _slugify(input_string: str, replacement: str = ""):
    """Turn any arbitrary string into a slug."""
    slug = re.sub(
        r"[^\w\s\-_]", replacement, input_string
    )  # Remove all non-word characters (everything except numbers and letters)
    slug = re.sub(r"\s+", "", slug)  # Replace all runs of whitespace
    slug = slug.lower()  # Convert the string to lowercase.
    return slug


def _slug_is_available(dsms: "DSMS", ktype_id: str, value: str) -> bool:
    """Check whether the id of a KItem is available in the DSMS or not"""
    response = _perform_request(
        dsms, f"api/knowledge/kitems/{ktype_id}/{value}", "head"
    )
    return response.status_code == 404


def _get_dataframe_column(
    dsms: "DSMS", kitem_id: str, column_id: int
) -> List[Any]:
    """Download the column of a dataframe container of a certain kitem"""

    response = _perform_request(
        dsms, f"api/knowledge/data/{kitem_id}/column-{column_id}", "get"
    )
    if not response.ok:
        message = f"""Something went wrong fetch column id `{column_id}`
        for kitem `{kitem_id}`: {response.text}"""
        raise ValueError(message)
    return response.json().get("array")


def _inspect_dataframe(
    dsms: "DSMS", kitem_id: str
) -> Optional[List[Dict[str, Any]]]:
    """Get column info for the dataframe container of a certain kitem"""
    response = _perform_request(dsms, f"api/knowledge/data/{kitem_id}", "get")
    if not response.ok and response.status_code == 404:
        dataframe = None
    elif not response.ok and response.status_code != 404:
        message = f"""Something went wrong fetching intospection
        for kitem `{kitem_id}`: {response.text}"""
        raise ValueError(message)
    else:
        dataframe = response.json()
    return dataframe


def _update_dataframe(dsms: "DSMS", kitem_id: str, data: pd.DataFrame):
    if data.empty:
        _delete_dataframe(kitem_id)
    else:
        buffer = io.BytesIO()
        data.to_json(buffer, indent=2)
        buffer.seek(0)
        response = _perform_request(
            dsms,
            f"api/knowledge/data/{kitem_id}",
            "put",
            files={"data": buffer},
        )
        if not response.ok:
            raise RuntimeError(
                f"Could not put dataframe into kitem with id `{kitem_id}`: {response.text}"
            )


def _delete_dataframe(kitem: "KItem") -> Response:
    logger.debug("Delete DataFrame for kitem with id `%s`.", kitem.id)
    return _perform_request(
        kitem.dsms, f"api/knowledge/data/{kitem.id}", "delete"
    )


def _commit_avatar(kitem) -> None:
    if kitem.avatar_exists:
        response = _perform_request(
            kitem.dsms, f"api/knowledge/avatar/{kitem.id}", "delete"
        )
        if not response.ok:
            message = (
                f"Something went wrong deleting the avatar: {response.text}"
            )
            raise RuntimeError(message)
    avatar = kitem.avatar.generate()
    buffer = io.BytesIO()
    avatar.save(buffer, "JPEG", quality=100)
    buffer.seek(0)
    encoded_image = base64.b64encode(buffer.getvalue())
    encoded_image_str = "data:image/jpeg;base64," + encoded_image.decode(
        "utf-8"
    )
    response = _perform_request(
        kitem.dsms,
        f"api/knowledge/avatar/{kitem.id}",
        "put",
        json={
            "croppedImage": encoded_image_str,
            "originalImage": encoded_image_str,
            "filename": kitem.name + ".jpeg",
        },
    )
    if not response.ok:
        raise RuntimeError(
            f"Something went wrong while updating the avatar: {response.text}"
        )


def _make_avatar(
    image: Optional[Union[str, Image.Image]] = None,
    encode_qr: Optional[str] = None,
) -> Image.Image:
    avatar = None
    if encode_qr:
        # this should be moved to the backend sooner or later
        qrcode = segno.make(encode_qr)
        if image:
            out = io.BytesIO()
            if isinstance(image, Image.Image):
                raise TypeError(
                    """When a QR Code is generated with an image as background,
                       its filepath must be a string"""
                )
            qrcode.to_artistic(
                background=image, target=out, scale=5, kind="jpeg", border=0
            )
            avatar = Image.open(out)
        else:
            avatar = qrcode.to_pil(scale=5, border=0)
    if image and not encode_qr:
        if isinstance(image, str):
            avatar = Image.open(image)
        else:
            avatar = image
    if not image and not encode_qr:
        raise RuntimeError(
            "Cannot generate avator. Neither `encode_qr` or `file` are specified."
        )
    return avatar


def _get_avatar(dsms: "DSMS", kitem_id: UUID) -> Image.Image:
    response = _perform_request(
        dsms, f"api/knowledge/avatar/{kitem_id}", "get"
    )
    buffer = io.BytesIO(response.content)
    return Image.open(buffer)


def _create_or_update_app_spec(app: "AppConfig", overwrite=False) -> None:
    """Create app specfication"""
    upload_file = {"def_file": io.StringIO(yaml.safe_dump(app.specification))}
    response = _perform_request(
        app.dsms,
        f"/api/knowledge/apps/argo/spec/{app.name}",
        "post",
        files=upload_file,
        params={"overwrite": overwrite},
    )
    if not response.ok:
        message = f"Something went wrong uploading app spec with name `{app.name}`: {response.text}"
        raise RuntimeError(message)
    return response.text


def _delete_app_spec(obj: "AppConfig") -> None:
    """Delete app specfication"""
    response = _perform_request(
        obj.dsms,
        f"/api/knowledge/apps/argo/spec/{obj.name}",
        "delete",
    )
    if not response.ok:
        message = f"Something went wrong deleting app spec with name `{obj.name}`: {response.text}"
        raise RuntimeError(message)
    return response.text


def _resolve_extends_id(value: str) -> str:
    """Plain KType ID of an `extends` value, which may be a spec file path
    such as `../specimen/specs/k-type.spec.yaml`."""
    if "/" not in value:
        return value
    parts = value.replace("\\", "/").split("/")
    for i, part in enumerate(parts):
        if part == "specs" and i > 0:
            return parts[i - 1]
    for part in parts:
        if part and not part.startswith("."):
            return part
    return value


def _parent_ktypes(ktype: "KType") -> "List[KType]":
    """The KTypes that `ktype` directly extends, fetched if not cached."""
    from dsms.knowledge.ktype import KType

    dsms = getattr(ktype, "dsms", None) or active_dsms()
    raw = getattr(ktype, "extends", None) or []
    parents = []
    for parent_id in [raw] if isinstance(raw, str) else raw:
        parent_id = _resolve_extends_id(parent_id)
        parent = dsms.session.ktypes.get(parent_id)
        if parent is None:
            try:
                parent = KType(**_get_ktype_full(dsms, parent_id))
            except Exception as exc:  # pylint: disable=broad-except
                logger.warning(
                    "Could not fetch parent KType `%s` of `%s`; its fields "
                    "are not inherited: %s",
                    parent_id,
                    ktype.id,
                    exc,
                )
                continue
            dsms.session.ktypes[parent_id] = parent
        parents.append(parent)
    return parents


def _inherited_custom_properties(
    ktype: "KType",
) -> "Optional[Dict[str, Any]]":
    """The KType's custom properties form including the sections it inherits.

    Same as the form the web UI shows: the sections of all ancestors,
    nearest first, then the KType's own. A section of a nearer KType
    replaces one with the same ID further up.
    """
    own = ktype.custom_properties
    own_sections = (own or {}).get("sections") or []
    taken = {section.get("id") for section in own_sections}
    seen = {str(ktype.id)}
    inherited = []
    base = own
    level = [ktype]
    while level:
        next_level = []
        for current in level:
            for parent in _parent_ktypes(current):
                if str(parent.id) in seen:
                    continue
                seen.add(str(parent.id))
                next_level.append(parent)
                form = parent.custom_properties or {}
                for section in form.get("sections") or []:
                    if section.get("id") not in taken:
                        taken.add(section.get("id"))
                        inherited.append(section)
                        base = base or form
        level = next_level
    if not inherited:
        return own
    return {**base, "sections": inherited + own_sections}


def _transform_custom_properties_schema(
    custom_properties: Any, ktype_custom_properties: Any
):
    if ktype_custom_properties and isinstance(ktype_custom_properties, dict):
        copy_properties = custom_properties.copy()
        transformed_sections = {}
        for section_def in ktype_custom_properties.get("sections", []):
            for input_def in section_def.get("inputs", []):
                label = input_def.get("label")
                if label in copy_properties:
                    entry = {
                        "id": input_def.get("id"),
                        "label": label,
                        "value": copy_properties.pop(label),
                        "measurement_unit": input_def.get("measurementUnit"),
                        "type": input_def.get("widget"),
                        "relationMapping": input_def.get("relationMapping"),
                    }
                    section_name = section_def.get("name")
                    if section_name not in transformed_sections:
                        transformed_sections[section_name] = {
                            "id": section_def.get("id"),
                            "name": section_name,
                            "entries": [],
                        }
                    transformed_sections[section_name]["entries"].append(entry)
        if copy_properties:
            logger.info(
                "Some custom properties were not found in the ktype spec: %s",
                copy_properties,
            )
            transformed_sections["General"] = _make_misc_section(
                copy_properties
            )
        response = {"sections": list(transformed_sections.values())}
    else:
        response = _transform_from_flat_schema(custom_properties)
    return response


def _transform_from_flat_schema(
    custom_properties: Dict[str, Any],
) -> Dict[str, Any]:
    return {"sections": [_make_misc_section(custom_properties)]}


def _make_misc_section(custom_properties: dict):
    """
    If the ktype_id is not found, return the custom_properties dictionary
    as is, wrapped in a section named "Misc".
    """
    section = {"id": generate_id(), "name": "Misc", "entries": []}
    for key, value in custom_properties.items():
        section["entries"].append(
            {
                "id": generate_id(),
                "label": key,
                "value": value,
            }
        )
    return section


def _map_data_type_to_widget(value):
    from dsms import KItem
    from dsms.knowledge.webform import KnowledgeItemReference, Widget

    widget = None
    is_list = isinstance(value, list)
    if isinstance(value, list):
        is_list = True
        types = []
        for val in value:
            dtype = type(val)
            if isinstance(val, str):
                types.append(Widget.MULTI_SELECT.value)
            if isinstance(val, (KItem, KnowledgeItemReference, dict)):
                types.append(Widget.KNOWLEDGE_ITEM.value)
            if isinstance(val, (int, float)):
                types.append(Widget.SLIDER.value)
        types = set(types)
        if len(types) > 1:
            raise ValueError(
                f"More than one widget type detected from data ({value}): {types} "
            )
        if len(types) == 0:
            warnings.warn(
                f"No widget type detected from data ({value}). Will set a default type: TEXT."
            )
            widget = Widget.TEXT.value
            dtype = str
        else:
            widget = types.pop()
    else:
        dtype = type(value)
        if isinstance(value, str):
            widget = Widget.TEXT.value
            dtype = type(value)
        elif isinstance(value, (int, float)):
            widget = Widget.NUMBER.value
        elif isinstance(value, bool):
            widget = Widget.CHECKBOX.value

        elif isinstance(value, (KItem, KnowledgeItemReference, dict)):
            raise ValueError(
                "KItems in the custom properties should be wrapped into a list."
            )
        else:
            raise ValueError(
                f"Unsupported data type: {type(value)}. Value: {value}"
            )
    return widget, is_list, dtype


def make_custom_properties_schema(metadata: List[Dict[str, Any]]) -> dict:
    """
    Convert a list of dictionaries representing metadata
    entries into a DSMS schema dict.

    The input should be a list of dictionaries,
    where each dictionary represents a metadata entry.
    The output is a dictionary in the DSMS schema,
    with a single section named "General",
    containing the given metadata entries.

    If the input is empty, the function will
    return an empty dictionary.

    :param metadata: The metadata list to convert.
    :return: A dictionary in the DSMS schema.
    """
    if metadata:
        for metadatum in metadata:
            metadatum["id"] = generate_id()
        metadata = {
            "sections": [
                {
                    "id": generate_id(),
                    "name": "General",
                    "entries": metadata,
                }
            ]
        }
    else:
        metadata = {}

    return metadata


def generate_id(prefix: str = "id") -> str:
    # Generate a unique part using time and random characters
    """
    Generates a unique id using a combination of the current time and 6 random characters.

    Args:
    prefix (str): The prefix to use for the generated id. Defaults to "id".

    Returns:
    str: The generated id.
    """
    unique_part = f"{int(time.time() * 1000)}"  # Milliseconds since epoch
    random_part = "".join(
        random.choices(string.ascii_lowercase + string.digits, k=6)  # nosec
    )
    # Combine prefix, unique part, and random part
    generated_id = f"{prefix}{unique_part}{random_part}"
    return generated_id


def _get_process_schemas(dsms: "DSMS"):
    from dsms.knowledge.ktype import ProcessSchema

    response = _perform_request(
        dsms,
        "api/knowledge-type/process-schemas/",
        "GET",
    )
    if not response.ok:
        raise ConnectionError(
            f"Failed to fetch process schemas: {response.text}"
        )
    schemas = {
        schema["id"]: ProcessSchema(**schema) for schema in response.json()
    }
    return schemas


def _update_process_schema(
    dsms: "DSMS", process_schema: "ProcessSchema"
) -> None:
    response = _perform_request(
        dsms,
        f"api/knowledge-type/process-schemas/{process_schema.id}",
        "put",
        json=process_schema.model_dump(
            include={"name", "spec"}, by_alias=True
        ),
    )
    if not response.ok:
        raise ConnectionError(
            f"Failed to update process schema: {response.text}"
        )
    process_schema.refresh()


def _delete_process_schema(
    dsms: "DSMS", process_schema: "ProcessSchema"
) -> None:
    response = _perform_request(
        dsms,
        f"api/knowledge-type/process-schemas/{process_schema.id}",
        "DELETE",
    )
    if not response.ok:
        raise ConnectionError(
            f"Failed to delete process schema: {response.text}"
        )


def to_kebab_case(name: str):
    """
    Converts a label string into a JSONPath-safe identifier.

    Replaces all non-alphanumeric characters with underscores so the result
    can be used as a JSON key and JSONPath dot-notation path segment.
    """
    sentence = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return sentence


def generate_mapping(ktype_id: str, webform: dict):
    """
    Extracts the RDF mapping from the webform spec

    :param ktype_id: ID of the knowledge type.
    :param webform: Webform data.
    :return: mapping in the form of a dictionary.
    """
    name_exists = False

    sections = webform["sections"]
    mappings = {}
    mappings["iri"] = webform.get("classMapping")
    mappings["suffix"] = "slug"
    mappings["source"] = f"{ktype_id}[*]"
    mappings["suffix_from_location"] = True
    mappings["custom_relations"] = []

    for section in sections:
        params = section.get("inputs")
        if params:
            for param in params:
                label = param.get("label")
                relation_mapping = param.get("relationMapping")
                relation_mapping_extra = param.get("relationMappingExtra")
                if relation_mapping:
                    widget = param.get("widget")
                    location = to_kebab_case(label)
                    rel_type = relation_mapping.get("type")
                    relation = relation_mapping.get("iri")
                    iri = relation_mapping.get("classIri")
                    unit = param.get("measurementUnit")
                    unit = (
                        {"unit": unit.get("iri") or unit.get("symbol")}
                        if unit
                        else {}
                    )

                    if rel_type == "object_property":
                        object_type = {"iri": iri, **unit}
                    else:
                        object_type = map_fieldtype_to_xsd(widget)

                    if widget in ("Knowledge item", "Vocabulary select"):
                        object_type = "anyURI"
                        rel_type = "object_property"

                    custom_relation = {
                        "object_location": location,
                        "relation": relation,
                        "relation_type": rel_type,
                        "object_type": object_type,
                    }
                    mappings["custom_relations"].append(custom_relation)

                    if widget == "Slider" and relation_mapping_extra:
                        custom_relation["object_location"] += "[0]"
                        if rel_type == "object_property":
                            custom_relation["object_type"] = {
                                "suffix": "min",
                                "iri": iri,
                                **unit,
                            }

                        mappings["custom_relations"].append(
                            {
                                "object_location": location + "[1]",
                                "relation": relation_mapping_extra.get("iri"),
                                "relation_type": relation_mapping_extra.get(
                                    "type"
                                ),
                                "object_type": (
                                    {
                                        "suffix": "max",
                                        "iri": relation_mapping_extra.get(
                                            "classIri"
                                        ),
                                        **unit,
                                    }
                                    if relation_mapping_extra.get("type")
                                    == "object_property"
                                    else object_type
                                ),
                            }
                        )

                if label and label.lower() == "name":
                    name_exists = True

    # if there is no Name field associated in the the custom form
    # then use default kitem name
    if not name_exists:
        mappings["custom_relations"].append(
            {
                "object_location": "Name",
                "relation": "http://www.w3.org/2000/01/rdf-schema#label",
                "relation_type": "annotation_property",
                "object_data_type": "string",
            }
        )
    if len(mappings["custom_relations"]) == 0:
        mapping = None
    else:
        mapping = mappings
    return mapping


def _get_user_groups(dsms: "DSMS"):
    """Fetch all user groups from the DSMS backend."""
    from dsms.knowledge.groups import Group, GroupList

    response = _perform_request(
        dsms,
        "api/users/groups",
        "get",
    )
    if not response.ok:
        raise ConnectionError(f"Failed to fetch user groups: {response.text}")
    groups = response.json()
    return GroupList([Group(**group) for group in groups])


def _get_group_members(dsms: "DSMS", group_id: str) -> List[Dict[str, Any]]:
    """Fetch members of a specific group from the DSMS backend."""
    from dsms.knowledge.groups import User

    response = _perform_request(
        dsms,
        f"api/users/groups/{group_id}/members",
        "get",
    )
    if not response.ok:
        raise ConnectionError(
            f"Failed to fetch members of group {group_id}: {response.text}"
        )
    return [User(**u) for u in response.json()]


def _create_group(
    dsms: "DSMS",
    name: str,
    description: str = "",
    parent_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a new group (top-level or subgroup) in the DSMS backend."""
    from dsms.knowledge.groups import Group

    if parent_id:
        url = f"api/users/groups/{parent_id}/subgroups"
    else:
        url = "api/users/groups"
    payload = {"name": name, "description": description}
    response = _perform_request(dsms, url, "post", json=payload)
    if not response.ok:
        raise ValueError(f"Failed to create group '{name}': {response.text}")
    return Group(**response.json())


def _update_group(
    dsms: "DSMS",
    group_id: str,
    name: Optional[str] = None,
    description: Optional[str] = None,
) -> Dict[str, Any]:
    """Update name or description of an existing group."""
    from dsms.knowledge.groups import Group

    payload = {}
    if name is not None:
        payload["name"] = name
    if description is not None:
        payload["description"] = description
    if not payload:
        raise ValueError(
            "At least one of name or description must be provided."
        )
    response = _perform_request(
        dsms, f"api/users/groups/{group_id}", "put", json=payload
    )
    if not response.ok:
        raise ValueError(f"Failed to update group {group_id}: {response.text}")
    return Group(**response.json())


def _delete_group(dsms: "DSMS", group_id: str) -> None:
    """Delete a group from the DSMS backend."""
    response = _perform_request(dsms, f"api/users/groups/{group_id}", "delete")
    if not response.ok:
        raise ValueError(f"Failed to delete group {group_id}: {response.text}")


def _add_group_member(dsms: "DSMS", group_id: str, user_id: str) -> None:
    """Add a user to a group."""
    response = _perform_request(
        dsms,
        f"api/users/groups/{group_id}/members",
        "post",
        json={"user_id": user_id},
    )
    if not response.ok:
        raise ValueError(
            f"Failed to add user {user_id} to group {group_id}: {response.text}"
        )


def _remove_group_member(dsms: "DSMS", group_id: str, user_id: str) -> None:
    """Remove a user from a group."""
    response = _perform_request(
        dsms,
        f"api/users/groups/{group_id}/members/{user_id}",
        "delete",
    )
    if not response.ok:
        raise ValueError(
            f"Failed to remove user {user_id} from group {group_id}: {response.text}"
        )


def _get_group_subgroups(dsms: "DSMS", group_id: str) -> List[Any]:
    """Fetch the direct child groups of a group."""
    from dsms.knowledge.groups import Group, GroupList

    response = _perform_request(
        dsms,
        f"api/users/groups/{group_id}/subgroups",
        "get",
    )
    if not response.ok:
        raise ConnectionError(
            f"Failed to fetch subgroups of group {group_id}: {response.text}"
        )
    return GroupList([Group(**g) for g in response.json()])


def _add_group_to_group(dsms: "DSMS", parent_id: str, child_id: str) -> None:
    """Link an existing group as a subgroup of another group."""
    response = _perform_request(
        dsms,
        f"api/users/groups/{parent_id}/subgroups/{child_id}",
        "post",
    )
    if not response.ok:
        raise ValueError(
            f"Failed to link group {child_id} under group {parent_id}: {response.text}"
        )


def _remove_group_from_group(
    dsms: "DSMS", parent_id: str, child_id: str
) -> None:
    """Detach a child group from its parent, promoting it back to top-level."""
    response = _perform_request(
        dsms,
        f"api/users/groups/{parent_id}/subgroups/{child_id}",
        "delete",
    )
    if not response.ok:
        raise ValueError(
            f"Failed to unlink group {child_id} from group {parent_id}: {response.text}"
        )


def _get_user_list(dsms: "DSMS"):
    """Fetch all users from the DSMS backend."""
    from dsms.knowledge.groups import User, UserList

    response = _perform_request(
        dsms,
        "api/users/",
        "get",
    )
    if not response.ok:
        raise ConnectionError(f"Failed to fetch users: {response.text}")
    users = response.json()
    return UserList([User(**user) for user in users])


def get_user_by_id(dsms: "DSMS", user_id: str) -> "User":
    """Fetch a single user by ID from the DSMS backend.

    Args:
        dsms: The DSMS instance to use for the request.
        user_id: The unique identifier of the user.

    Returns:
        User object for the given ID.
    """
    from dsms.knowledge.groups import User

    response = _perform_request(
        dsms,
        f"api/users/{user_id}",
        "get",
    )
    if not response.ok:
        raise ValueError(f"Failed to fetch user {user_id}: {response.text}")
    return User(**response.json())


def _get_schema_data(dsms: "DSMS", kitem_id: str) -> List[Dict[str, Any]]:
    """Fetch all semantic schema data entries for a KItem from the backend.

    Uses the `schema-data` routes, which every DSMS 5.x backend offers (5.1
    adds `semantic-schema-data` and keeps `schema-data` until 6.0).
    """
    response = _perform_request(
        dsms, f"api/knowledge/kitems/{kitem_id}/schema-data", "get"
    )
    if not response.ok:
        raise ValueError(
            f"Failed to fetch schema data for kitem `{kitem_id}`: {response.text}"
        )
    return response.json()


def _put_schema_data(
    dsms: "DSMS",
    kitem_id: str,
    schema_id: str,
    content: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Create or update a single schema-data entry for a KItem."""
    response = _perform_request(
        dsms,
        f"api/knowledge/kitems/{kitem_id}/schema-data/{schema_id}",
        "put",
        json={"content": content},
    )
    if not response.ok:
        raise ValueError(
            f"Failed to put schema data `{schema_id}` for kitem `{kitem_id}`: {response.text}"
        )
    return response.json()


def _delete_schema_data(dsms: "DSMS", kitem_id: str, schema_id: str) -> None:
    """Delete a single schema-data entry for a KItem."""
    response = _perform_request(
        dsms,
        f"api/knowledge/kitems/{kitem_id}/schema-data/{schema_id}",
        "delete",
    )
    if not response.ok:
        raise ValueError(
            f"Failed to delete schema data `{schema_id}` for kitem `{kitem_id}`: {response.text}"
        )


def _update_schema_data(kitem: "KItem", old_kitem: Dict[str, Any]) -> None:
    """Sync semantic schema data between the local KItem and the backend.

    *old_kitem* is the backend's KItem payload. DSMS 5.1 returns the entries
    as `semantic_schema_data`; older backends return none.
    """
    old_entries = {
        e["schema_id"]: e.get("content")
        for e in (
            old_kitem.get("semantic_schema_data")
            or old_kitem.get("schema_data")
            or []
        )
    }
    new_entries = {
        e.schema_id: e.content for e in (kitem.semantic_schema_data or [])
    }

    for schema_id, content in new_entries.items():
        if schema_id not in old_entries or old_entries[schema_id] != content:
            _put_schema_data(kitem.dsms, str(kitem.id), schema_id, content)

    for schema_id in old_entries:
        if schema_id not in new_entries:
            _delete_schema_data(kitem.dsms, str(kitem.id), schema_id)


# ---------------------------------------------------------------------------
# DSMS archives (export and import of kitems)
# ---------------------------------------------------------------------------

_ARCHIVE_TIMEOUT = 3600


def _archive_request(
    dsms: "DSMS",
    route: str,
    timeout: Optional[float],
    open_body=None,
    retry: bool = True,
    **kwargs,
) -> Response:
    """Request for the archive routes.

    Unlike `_perform_request`, the body is not read for debug logging, so a
    streamed export is not loaded into memory. `open_body` returns fresh
    request kwargs (e.g. a reopened upload file), so a retry after
    re-authentication sends the body again.
    """
    from urllib.parse import urljoin

    import requests

    body = open_body() if open_body else {}
    try:
        response = requests.post(
            urljoin(str(dsms.config.host_url), route),
            headers=dsms.headers,
            verify=dsms.config.ssl_verify,
            timeout=timeout,
            **body,
            **kwargs,
        )
    finally:
        for value in body.get("files", {}).values():
            value[1].close()
    if (
        response.status_code == 401
        and dsms.config.enable_auto_reauth
        and retry
    ):
        logger.info("Token expired. Will re-authenticate.")
        response.close()
        dsms.config = dsms.config.model_validate(dsms.config)
        return _archive_request(
            dsms, route, timeout, open_body=open_body, retry=False, **kwargs
        )
    return response


def _archive_filename(response: Response) -> Optional[str]:
    disposition = response.headers.get("Content-Disposition", "")
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', disposition)
    return Path(match.group(1)).name if match else None


def _export_archive(
    dsms: "DSMS",
    kitem_ids: List[str],
    path: Optional[Union[str, Path]] = None,
    include_context_members: bool = False,
    include_linked: bool = False,
    timeout: Optional[float] = _ARCHIVE_TIMEOUT,
) -> Path:
    """POST /api/knowledge/kitems/export, streamed into a file."""
    payload = {
        "kitem_ids": kitem_ids,
        "include_context_members": include_context_members,
        "include_linked": include_linked,
    }
    if path is not None and not Path(path).is_dir():
        payload["filename"] = Path(path).name.split(".")[0]
    response = _archive_request(
        dsms,
        "api/knowledge/kitems/export",
        json=payload,
        stream=True,
        timeout=timeout,
    )
    with response:
        if not response.ok:
            raise ValueError(
                f"Failed to export kitems {kitem_ids}: {response.text}"
            )
        name = _archive_filename(response) or "dsms-archive.dsms.zip"
        if path is None:
            target = Path.cwd() / name
        elif Path(path).is_dir():
            target = Path(path) / name
        else:
            target = Path(path)
        omitted = response.headers.get("X-DSMS-Omitted")
        if omitted:
            warnings.warn(
                "These kitems are linked or in an exported context but were "
                f"left out because you cannot read them: {omitted}"
            )
        with open(target, "wb") as fh:
            for chunk in response.iter_content(chunk_size=1 << 20):
                fh.write(chunk)
    return target


def _import_archive(
    dsms: "DSMS",
    path: Union[str, Path],
    on_conflict: str = "fail",
    dry_run: bool = False,
    timeout: Optional[float] = _ARCHIVE_TIMEOUT,
) -> Dict[str, Any]:
    """POST /api/knowledge/kitems/import. Returns the import report.

    A report with ok=False (status 422) is returned, not raised, so callers
    can inspect the per-kitem errors.
    """
    path = Path(path)

    def open_body():
        return {
            "files": {"file": (path.name, open(path, "rb"), "application/zip")}
        }

    response = _archive_request(
        dsms,
        "api/knowledge/kitems/import",
        open_body=open_body,
        params={"on_conflict": on_conflict, "dry_run": str(dry_run).lower()},
        timeout=timeout,
    )
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and "kitems" in body:
        return body
    raise ValueError(f"Failed to import archive `{path}`: {response.text}")
