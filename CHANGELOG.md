# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [5.2.0] - 2026-12-22

For DSMS 5.2. Scripts and notebooks with one client need no changes; programs with several clients should read "The DSMS client" in the SDK docs.

### Fixed

- Errors from the KType endpoints (create, update, list, get, delete, restore, export) are raised with readable text, e.g. `name: needs a capital letter, e.g. 'Test'`, instead of the raw JSON response.
- A web page returned instead of a schema file (the login page of a private repository) raises a clear `requests.HTTPError` instead of a YAML `ScannerError`.
- Several `DSMS` clients in one process no longer share their state. Before, all clients shared one session: `dsms[id]` could return a KItem that another client had loaded, without a permission check, and lazy loads (attachments, data frames, linked KItems, apps, avatars) and commits used the client created last, so in a service with one client per user token a request could run with another user's token. Now each client has its own session, and SDK objects keep using the client they were loaded with.
- Importing the SDK no longer shows Pydantic deprecation warnings. Three model validators (`AppConfig`, `MeasurementUnit`, `WebformMeasurementUnit`) used the form with `cls` and the model as arguments, which Pydantic deprecated in 2.12 and will not accept in 3.0. They are instance methods now and behave as before.
- A token passed to `DSMS(token=...)` or `Configuration(token=...)` now wins over credentials from the environment. Before, service account credentials from the environment always took precedence, including `KEYCLOAK_CLIENT_ID`/`KEYCLOAK_CLIENT_SECRET`, which the DSMS services set for their own service account. A script or app that passed a user's token in such an environment acted as the service account, and the KItems it created were owned by the service account. Credentials passed as arguments together with a token keep their priority over the token.
- `DSMS(client_id=..., client_secret=..., realm=...)` works. Before, these fields could only be passed under their environment names (e.g. `DSMS_CLIENT_ID=...`), and their field names failed with "Extra inputs are not permitted".
- The docs example for logging in with user name and password used `host=` instead of `host_url=`.
- KItems whose custom properties do not fit the current form of their KType load again. Before, a KItem with e.g. a select value that is no longer an option could not be loaded at all with strict validation, the default, so it could not be read or repaired with the SDK. Now such a property is kept as stored in DSMS and causes a warning; values you set in the SDK are still checked.
- Changing one custom property, e.g. `kitem.custom_properties.Width = 1`, is checked against the form of the KType, as when the KItem is created. Before, only creating a KItem or replacing all its custom properties was checked, and any value could be set this way. An invalid value raises a `ValueError` and the previous value is kept.
- KItems and KTypes that use a widget type this SDK version does not know, e.g. one added to DSMS later, load and can be created. Before, they failed to load. The values of such custom properties are not checked, which causes a warning.

### Added

- Schema files (`schema.oold.yaml`, its `allOf` parents and `transform.simplified.jsonata`) used by `KItem.populate_schema()` are read through the knowledge-type service of the DSMS instance (`api/knowledge-type/git-sources/schema-file`). It reads schemas in private repositories (e.g. GitLab) with the token of the registered git source, so their k-types work from the SDK too. DSMS instances without that route are handled as before: the file is fetched directly. `schema_to_oold()`, `schema_to_webform()` take an optional `dsms` argument for this.
- `DSMS.get_schema_file(url, file_name=None)` returns the text of a semantic schema file, read through the DSMS instance like the files of `populate_schema()`. With `file_name`, it reads another file of the same `specs/` folder, e.g. `schema.simplified.json` next to the `schema.oold.yaml` of a k-type. Apps that may only reach DSMS can read schemas this way.
- `KItem(..., dsms=client)` and `AppConfig(..., dsms=client)` to create an object for a given client.
- `DSMS.set_token()`: use a new access token, for example when the token copied from the web UI has expired. Objects loaded with the client use it right away, so there is no need to create a new client and load them again. Objects keep the client they were loaded with, so a new client would not help them.
- A warning when a KItem is created with a client that is authenticated with a service account, since the service account will own the KItem.
- `Configuration.uses_service_account`.

### Changed

- See "The DSMS client" in the SDK docs for how objects belong to clients and for upgrading notes.
- New objects belong to the client passed as `dsms=`, else to the client whose method creates them, else to the client created last in the current thread or task, else to the client created last in the process. Scripts and notebooks with one client work as before.
- `dsms.add()` and `dsms.delete()` bind the object to that client, so the commit uses it.
- When DSMS rejects a token (401) and the client has no credentials to log in again (only a token), the SDK warns and points to `DSMS.set_token()` instead of retrying the request with the same token.

### Deprecated

- `strict_validation` (`DSMS_STRICT_VALIDATION`). It was needed to load KItems whose custom properties no longer fit their form, which now works without it. Setting it to `False` still skips the checks of custom properties when you create a KItem, warns, and will be removed in 6.0. Turning it off also no longer warns for every custom property.
- Class-level access to `Session.dsms`, `Session.kitems`, `Session.ktypes` and `Session.buffers`. It refers to the active client and emits a `DeprecationWarning`. Use `dsms.session` of your client.

### Removed

- The class attributes `Buffers.added` and `Buffers.deleted`; buffers belong to a client now (`dsms.buffers`).

---

## [5.1.0] - 2026-12-06

For DSMS 5.1. The semantic schema data and `populate_schema()` need a DSMS 5.1 backend; see below.

### Added

- `KItem.semantic_schema_data` and `DSMS.get_semantic_schema_data()`: the new names for the semantic schema data of a KItem (one entry per semantic schema of its k-type; not the custom properties).
- A KItem read from the backend carries its semantic schema data, and a commit deletes an entry that was removed locally and does not resend unchanged entries. This needs the matching knowledge-service change (DSMS 5.1), which returns the entries with every KItem; with older backends the field stays `None` (not loaded) and a commit leaves the stored entries untouched.

### Changed

- `KItem.populate_schema()` (and the `{schema_id: input}` shorthand) sends the OO-LD document. The backend converts it to the form the web UI displays, so the SDK no longer needs to know that form. This needs DSMS 5.1: an older backend stores the document as it is, and the web UI does not show it.

### Deprecated

- `dsms.knowledge.semantics.schema_to_webform()`: the backend does this conversion. Use `schema_to_oold()`. It will be removed in 6.0.
- `KItem.schema_data` (attribute and keyword argument) and `DSMS.get_schema_data()`. They still work and emit a `DeprecationWarning`; they will be removed in 6.0.

---

## [5.0.2] - 2026-12-04

### Fixed

- Emptying the affiliations, contacts or external links of a KItem now removes them on commit. Before, the empty list was left out of the update request, so the old entries stayed. Removing contacts and affiliations also needs the matching knowledge-service fix (#16).

---

## [5.0.1] - 2026-12-04

### Fixed

- Custom properties of a KItem now include the fields its KType inherits through `spec.extends`, as the web UI does. Before, an inherited knowledge-item field was sent without its relation mapping, so the linked KItems were connected with `dcterms:hasPart` instead of the field's relation (e.g. `obi:OBI_0000293`).
- `KType.extends` holds the parent KType ID(s) from the spec. It is read-only and not sent when a KType is updated.

---

## [5.0.0] - 2026-11-25

### Breaking changes

- KType forms are now plain specs: `KType.webform_schema` and `KType.webform_schema_id` are removed in favour of the dict `KType.custom_properties`. The `WebformSchema` model and `DSMS.webform_schemas` are removed, and webform schemas can no longer be committed.
- `KItem.user_groups` is removed (the value is silently ignored when passed) and `UserGroup` is no longer exported from `dsms.knowledge.properties`. Use `KItem.access_properties` instead.
- Python 3.10 or newer is required (3.8 and 3.9 are no longer supported).

### Added

**Access control (RBAC)**
- `KItem.access_properties: Optional[KItemAccessProperties]` with a `visibility` (`"restricted"` (default), `"internal"` or `"public"`) and a list of `grants: List[AccessGrant]`.
- `AccessGrant` model (`id`, `type` = `"user"` or `"group"`, `role`) with an `access_level` property listing the granted operations. Duplicate `(id, type)` grants are rejected.
- `KItemAccessProperties.by_id`, `by_role` and `operation_by_principal` lookups.
- `Role` enum (`MEMBER=1`, `CONTRIBUTOR=2`, `OWNER=3`) and `OperationType` enum (`create`, `read`, `update`, `delete`, `manage`). Roles accept names (`"owner"`) or integers as input and serialize as lowercase strings in JSON (`"member"`, `"contributor"`, `"owner"`).
- `RoleMapping` enum with `get_operations`, `min_access_level` and `max_access_level`. The last two return a `Role` and raise `ValueError` for operations no role grants (e.g. `CREATE`).
- Access properties are sent when a KItem is created, and changes to them are committed on update. Only fields you set are sent, so changing just the `visibility` keeps the existing grants.
- The access models live in `dsms.knowledge.properties.access`; `KItemAccessProperties` is also exported from `dsms.knowledge.properties`.

**Users and groups**
- `dsms.knowledge.groups` module with `User` (`id`, `username`, optional `firstName`, `lastName`, `email`, `user_groups`), `UserList` (`by_id`, `by_username`), `BaseGroup`, `Group` (with nested `subgroups`) and `GroupList` (`flat`, `by_id`, `by_name`).
- `DSMS.users` and `DSMS.user_groups` cached properties with `refresh_users()` / `refresh_user_groups()`.
- `DSMS.get_user(user_id)`, also available as `dsms.knowledge.utils.get_user_by_id(dsms, user_id)`.
- Group management on `DSMS`: `create_group(name, description="", parent_id=None)`, `update_group`, `delete_group`, `get_group_members`, `add_group_member`, `remove_group_member`.
- Nested groups on `DSMS`: `get_group_subgroups`, `add_group_to_group`, `remove_group_from_group`.

**KType semantic specs**
- `KType.custom_properties`: the custom properties spec (sections with inputs, camelCase keys) used to validate and convert KItem custom properties.
- `KTypeSpec` model capturing the full semantic spec of a KType: ontology classes, relations, semantic schema references (own and inherited via `resolved_ontology_classes` / `resolved_semantic_schemas`), inheritance, context settings, tags, versioning and stash state.
- Sub-models: `OntologyClassSpec`, `SemanticSchemaRef`, `RelationSpec`.
- `KTypeV2(KType)` response model with an optional `spec: KTypeSpec` field.
- Request models: `CreateKTypeRequest`, `KTypeSpecPayload`.
- All of these models are exported from `dsms.knowledge`.
- KType spec methods on `DSMS`: `list_ktypes`, `get_ktype`, `get_ktype_spec`, `create_ktype`, `update_ktype_spec`, `delete_ktype`, `restore_ktype_stash`, `export_ktype`. Importing KTypes from git repositories is done through the git sources of knowledge-type-service and isn't wrapped by the SDK yet.
- `DSMS.get_ktypes_by_parent(parent_id)` returns the KTypes that extend the given KType.

**Schema data on KItems**
- `KItemSchemaData` model (`schema_id`, `content`) and `KItemSchemaDataList` helper with `.by_schema_id` lookup.
- `KItem.schema_data: Optional[List[KItemSchemaData]]` field. It also accepts a `{schema_id: input_data}` dict, which is passed through `populate_schema` when the KItem is created.
- `KItem.populate_schema(schema_id, input_data)` looks up the schema in the KType spec, applies the schema's simplified input transform if it has one, and stores the result as form content (`sections` / `entries`) in `schema_data`. KItem IRIs are resolved to KItem references and vocabulary fields to vocabulary terms. Raises `ValueError` if the KType has no spec or does not list the schema.
- `schema_to_webform(schema_url, input_data, dsms=None)` and `schema_to_oold(schema_url, input_data)` in `dsms.knowledge.semantics`.
- `DSMS.get_schema_data(kitem_id)`.
- Committing a KItem whose `schema_data` is not `None` creates, updates and deletes entries via `PUT`/`DELETE` on `api/knowledge/kitems/{kitem_id}/schema-data/{schema_id}`.

**DSMS archives**
- `DSMS.export_kitems(kitem_ids, path=None, include_context_members=False, include_linked=False)` saves the KItems as a `.dsms.zip` archive and returns its path. KItems pulled in by the include options that you cannot read are left out with a warning.
- `DSMS.import_kitems(path, on_conflict="fail", dry_run=False)` imports an archive; `on_conflict` is `"fail"`, `"skip"` or `"replace"`. Returns an `ArchiveImportReport` (`dsms.knowledge.archive`). If any KItem has an error nothing is written, `ok` is `False` and `all_errors` lists the reasons.

**Context SPARQL**
- `SparqlInterface.query_context(context_id, query)`: `POST /api/knowledge/sparql/context`.
- `SparqlInterface.graph_context(context_id, query)`: `POST /api/knowledge/graph/context`.

**Search and list additions**
- `DSMS.search()` gains `contexts: List[str]` (filter by context KItem IDs), `attachment_extensions: List[str]` (filter by file extension) and `visibility` (`"restricted"`, `"internal"` or `"public"`).
- `DSMS.get_kitems()` gains the keyword-only filters `user_id` and `name` (substring match); `limit` and `offset` keep their positions.

**KItemCompactedModel additions**
- `has_contexts: bool`: whether the KItem belongs to at least one context.
- `attachment_extensions: Optional[List[str]]`: unique file extensions in the KItem's attachments.
- `avatar_exists` moved from `KItem` to the shared `KItemCompactedModel` base.

**Custom properties and process schemas**
- `Widget` enum gains `ARRAY_GROUP`, `DATE`, `DATETIME` (`"Date-time"`, `"Datetime"` is accepted too), `KEY_VALUE_PAIRS`, `LATEX`, `STAR_RATING`, `URL` and `VOCABULARY_SELECT`.
- `Date` and `Date-time` entries accept strings or `date` / `datetime` values.
- `Input.vocabulary_url` for vocabulary select inputs. In the semantic mapping, `Vocabulary select` values are mapped as IRIs, like knowledge item references.
- `ProcessSchemaSpec` gains `required` and `cardinality` (`"one"` or `"many"`).

### Changed

- Custom properties are validated against `KType.custom_properties`, and flat custom property dicts are converted using it (previously the webform schema).
- `KItemSearchResult.fuzzy` can be the string `"id"` when a KItem was found by exact UUID match.
- `to_kebab_case` replaces every run of non-alphanumeric characters with `_` (previously spaces with `-`). This changes the property locations in mappings generated by `generate_mapping`.
- `KItem.created_at` and `updated_at` are typed `Optional[datetime]` and parsed by pydantic.

### Deprecated

- `KItem.authors`: the server no longer populates this field. Use `access_properties` instead.
- `KItem.rdf_exists`: the server no longer populates this field.

### Removed

- `KType.webform_schema`, `KType.webform_schema_id`, the `WebformSchema` model (also from the `dsms` and `dsms.knowledge` exports) and `DSMS.webform_schemas`.
- `KItem.user_groups` and the `UserGroup` export from `dsms.knowledge.properties`.

### Fixed

- Username and password login sends base64-encoded Basic credentials.
- KItems whose KType is missing from the locally cached KTypes (e.g. on instances with many KTypes) fetch the KType on demand instead of raising `TypeError`.
- `KItem.avatar.download()` works again.
- KItem timestamps with a trailing `Z` are parsed.
- Unit lookup for dataframe columns and custom properties (`get_unit()`, `convert_to()`) works with the current knowledge graph format and with property names containing spaces or parentheses.
- Select, radio and multi-select custom properties without select options raise a clear `ValueError` instead of an `AttributeError`.
- Custom properties are validated against the KType's form again: select options, default values, ranges and measurement units come from the spec.
- KItems with the newer widgets (`URL`, `LaTeX`, `Star rating`, `Vocabulary select`, `Key-value pairs`, `Array group`) validate instead of raising "Widget type is not mapped to a data type". Without strict validation, unknown widgets are accepted with a warning.
- Updating a KItem sends its grants only when they changed, so contributors can edit KItems they can't manage, and grant changes made meanwhile aren't overwritten. Grants appended to a new `KItemAccessProperties` are sent too.
- Committing a KType no longer fails when refreshing it afterwards, and a fetched KType with a process schema no longer creates that schema again (`process_schema_id` is taken from the nested schema).
- KType IDs and names may be up to 100 characters, as in the backend.

### Maintenance

- New dependency `semantic-schemas>=0.7`. It brings in `jsonata-python`, which `populate_schema` needs for simplified input transforms, as well as `pyshacl` and `pyyaml`.
- Supported Python versions are 3.10 to 3.14.
- Relaxed dependency pins: `pydantic>=2,<3`, `rdflib>=6,<8`, `pandas>=2,<4`, `segno>=1.6,<2`, `pydantic-settings>=2,<3`, `oyaml>=1`.
- Upgraded pre-commit hooks (`pre-commit-hooks` v6, `black` 26, `isort` 8, `setup-cfg-fmt` v3, `bandit` 1.9.4) and `pylint` 3.3.9; aligned `isort` with `black`'s 79-character line length.
- `pytest-nbmake` moved to the `docs` extras; documentation and tutorial notebooks refreshed, with a new semantic schemas tutorial.

---

## [4.0.0]

### Added

- Pydantic v2 migration (`BaseModel`, `field_validator`, `field_serializer`, `model_dump`).
- Service-account authentication via `client_id` / `client_secret` (Keycloak).
- `KItemAccessProperties` groundwork, `UserGroup` model.
- `AppConfig` and `DSMS.apps` for managing application configurations.
- `ProcessSchema` and `WebformSchema` models on `KType`.

### Changed

- Minimum Python version raised to 3.10.
- `KType.id` accepts both `UUID` and `str`.
- `Configuration` uses `pydantic-settings` for environment-variable loading.

---

## [3.x]

- Triplestore / SPARQL interface (`SparqlInterface`, subgraph CRUD).
- `Attachment`, `Avatar`, `ExternalLink`, `LinkedKItems` property models.
- DataFrame integration via `dataframe` field on `KItem`.
- `DSMS.search()` initial implementation.

---

## [2.x]

- Initial Pydantic v1 models for `KItem` and `KType`.
- Basic CRUD operations via `DSMS.add()`, `DSMS.delete()`, `DSMS.commit()`.
- Annotation support.

---

## [< 2.0.0]

- Initial release.
