"""
Sealing a validator's format configuration.

`jsonschema` only validates :kw:`format` when a `FormatChecker` is provided,
and even then a checker silently accepts formats it does not know about.
`Validator.seal_formats` uses the schema, registry and format checker which a
validator already has to confirm -- once, up front -- that every reachable
:kw:`format` is registered, and returns an equivalent validator which carries
a frozen copy of everything it needed.

The returned validator never retrieves resources from the registry which was
used to seal it, and is insulated from later changes to the original schema,
registry or format checker.  A new call to ``seal_formats`` is needed to pick
up such changes.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from urllib.parse import urldefrag, urljoin

from attrs import evolve
from referencing import Registry, Resource
import referencing
import referencing.jsonschema

from jsonschema import _format, exceptions

_DRAFT202012 = "https://json-schema.org/draft/2020-12/schema"

#: The dialects which this module recognizes but does not seal.
_OTHER_DIALECTS = frozenset(
    {
        "http://json-schema.org/draft-03/schema",
        "http://json-schema.org/draft-04/schema",
        "http://json-schema.org/draft-06/schema",
        "http://json-schema.org/draft-07/schema",
        "https://json-schema.org/draft/2019-09/schema",
    },
)

#: Keywords whose value is a single subschema.
_VALUE_KEYWORDS = (
    "additionalProperties",
    "contains",
    "else",
    "if",
    "items",
    "not",
    "propertyNames",
    "then",
    "unevaluatedItems",
    "unevaluatedProperties",
)

#: Keywords whose value is an array of subschemas.
_ARRAY_KEYWORDS = ("allOf", "anyOf", "oneOf", "prefixItems")

#: Keywords whose value maps names (or patterns) to subschemas.
_MAPPING_KEYWORDS = ("dependentSchemas", "patternProperties", "properties")


class _RetrievalCache:
    """
    A registry which retrieves any given URI at most once.

    Both successful and failed retrievals are remembered, so that a resource
    URI is handed to the underlying retrieval function no more than once
    while a schema is being sealed.
    """

    def __init__(self, registry):
        self._retrieve = registry._retrieve
        self._cache = {}
        self.registry = evolve(registry, retrieve=self._cached)

    def _cached(self, uri):
        try:
            outcome = self._cache[uri]
        except KeyError:
            try:
                outcome = (self._retrieve(uri), None)
            except Exception as raised:  # noqa: BLE001 - re-raised below
                outcome = (None, raised)
            self._cache[uri] = outcome

        resource, problem = outcome
        if problem is not None:
            raise problem
        return resource


def _normalized(uri):
    return uri.rstrip("#") if isinstance(uri, str) else uri


def _dialect_of(validator):
    return _normalized(validator.ID_OF(validator.META_SCHEMA))


def _specification_for(validator):
    return referencing.jsonschema.specification_with(
        dialect_id=_dialect_of(validator) or "urn:unknown-dialect",
        default=referencing.Specification.OPAQUE,
    )


def _target_uri(resolver, ref):
    """
    The URI which ``resolver`` will retrieve for ``ref``, without a fragment.

    Mirrors the logic of `referencing.Resolver.lookup`.
    """
    if ref.startswith("#"):
        return resolver._base_uri
    return urldefrag(urljoin(resolver._base_uri, ref))[0]


def _checkers_of(checker):
    """
    A snapshot of the formats which ``checker`` currently knows, if any.
    """
    if checker is None:
        return None
    checkers = getattr(checker, "checkers", None)
    if not isinstance(checkers, Mapping):
        raise exceptions.FormatSealError(
            f"Unable to inspect the format checker {checker!r}: it does not "
            "expose a mapping of registered formats.",
        )
    return dict(checkers)


def _freeze_resource(resource, memo):
    key = id(resource)
    frozen = memo.get(key)
    if frozen is not None:
        return frozen

    try:
        contents = deepcopy(resource.contents)
    except Exception as error:
        raise exceptions.FormatSealError(
            f"Unable to freeze resource {resource!r}: {error}",
        ) from error

    frozen = Resource(
        contents=contents,
        specification=resource._specification,
    )
    memo[key] = frozen
    return frozen


class _Sealer:
    def __init__(self, validator, schema, specification, resolver, checkers):
        self._validator = validator
        self._schema = schema
        self._specification = specification
        self._resolver = resolver
        self._checkers = checkers

        self._used_formats = set()
        self._used_resources = {}
        self._seen = set()

    def seal(self):
        self._walk(self._schema, self._resolver)
        return self._validator.__class__(
            schema=self._schema,
            format_checker=self._frozen_checker(),
            registry=self._frozen_registry(),
        )

    def _enter(self, resolver, subschema):
        if isinstance(subschema, (Mapping, bool)):
            return resolver.in_subresource(
                self._specification.create_resource(subschema),
            )
        return resolver

    def _walk(self, contents, resolver):
        if contents is True or contents is False:
            return
        if not isinstance(contents, Mapping):
            raise exceptions.FormatSealError(
                f"Unable to seal an invalid schema: {contents!r} is not a "
                "schema.",
            )

        # The same (sub)schema at the same base URI has already been seen --
        # this is a reference cycle, not new information.
        key = (id(contents), resolver._base_uri)
        if key in self._seen:
            return
        self._seen.add(key)

        self._check_dialect(contents)

        if "$dynamicRef" in contents:
            raise exceptions.FormatSealError(
                "$dynamicRef cannot be sealed; its target is only known at "
                "validation time.",
            )

        self._check_format(contents)

        ref = contents.get("$ref")
        if ref is not None:
            resolved = self._resolve(resolver, ref)
            self._walk(resolved.contents, resolved.resolver)

        for keyword in _VALUE_KEYWORDS:
            if keyword in contents:
                subschema = contents[keyword]
                self._walk(subschema, self._enter(resolver, subschema))

        for keyword in _ARRAY_KEYWORDS:
            subschemas = contents.get(keyword)
            if isinstance(subschemas, (list, tuple)):
                for subschema in subschemas:
                    self._walk(subschema, self._enter(resolver, subschema))

        for keyword in _MAPPING_KEYWORDS:
            subschemas = contents.get(keyword)
            if isinstance(subschemas, Mapping):
                for subschema in subschemas.values():
                    self._walk(subschema, self._enter(resolver, subschema))

    def _check_dialect(self, contents):
        declared = _normalized(contents.get("$schema"))
        if declared is None or declared == _DRAFT202012:
            # Schemas which don't declare a dialect are treated as Draft
            # 2020-12.
            return
        if declared in _OTHER_DIALECTS:
            raise exceptions.FormatSealError(
                f"Unable to seal schema using draft {declared!r}; only "
                "Draft 2020-12 is supported.",
            )
        raise exceptions.FormatSealError(
            f"Unable to seal schema using unknown draft {declared!r}.",
        )

    def _check_format(self, contents):
        format = contents.get("format")
        if format is None:
            return
        if not isinstance(format, str):
            raise exceptions.FormatSealError(
                f"The format {format!r} is not a string.",
            )
        if self._checkers is None or format not in self._checkers:
            raise exceptions.FormatSealError(
                f"Unable to seal format {format!r}: no checker is registered "
                "for it.",
            )
        self._used_formats.add(format)

    def _resolve(self, resolver, ref):
        if not isinstance(ref, str):
            raise exceptions.FormatSealError(
                f"The reference {ref!r} is not a string.",
            )
        try:
            resolved = resolver.lookup(ref)
            uri = _target_uri(resolver, ref)
            registry = resolved.resolver._registry
            try:
                resource = registry[uri]
            except KeyError:
                resource = registry.get_or_retrieve(uri).value
        except Exception as error:
            raise exceptions.FormatSealError(
                f"Unable to resolve reference {ref!r}: {error}",
            ) from error

        self._used_resources.setdefault(uri, resource)
        return resolved

    def _frozen_checker(self):
        if self._checkers is None:
            return None
        # Only the registered functions and their declared exception types
        # are retained, and none of them is ever called while sealing.
        frozen = _format.FormatChecker(formats=())
        frozen.checkers = {
            format: self._checkers[format]
            for format in self._used_formats
        }
        return frozen

    def _frozen_registry(self):
        registry = Registry()
        memo = {}

        root_uri = self._specification.id_of(self._schema) or ""
        root = self._specification.create_resource(self._schema)

        for uri, resource in self._used_resources.items():
            if uri == root_uri and resource.contents is self._schema:
                frozen = root
            else:
                frozen = _freeze_resource(resource, memo)
            registry = registry.with_resource(uri, frozen)

        return registry.with_resource(root_uri, root)


def seal(validator):
    """
    Seal a validator's format configuration.

    See `jsonschema.protocols.Validator.seal_formats`.
    """
    if validator._ref_resolver is not None:
        raise exceptions.FormatSealError(
            "seal_formats requires a referencing.Registry; it cannot seal a "
            "validator created with a deprecated RefResolver.",
        )

    if _dialect_of(validator) != _DRAFT202012:
        raise exceptions.FormatSealError(
            f"Unable to seal a {validator.__class__.__name__}; only "
            "Draft 2020-12 validators can be sealed.",
        )

    try:
        schema = deepcopy(validator.schema)
    except Exception as error:
        raise exceptions.FormatSealError(
            f"Unable to copy the schema: {error}",
        ) from error

    # Structure first: confirm the schema is itself a valid Draft 2020-12
    # schema before looking at any of its formats.
    try:
        validator.__class__.check_schema(schema)
    except exceptions.SchemaError as error:
        raise exceptions.FormatSealError(
            f"Unable to seal an invalid schema: {error.message}",
        ) from error

    specification = _specification_for(validator)
    root_uri = specification.id_of(schema) or ""
    cached = _RetrievalCache(validator._resolver._registry)

    root = specification.create_resource(schema)
    resolver = cached.registry.with_resource(root_uri, root).resolver(
        base_uri=root_uri,
    )

    return _Sealer(
        validator=validator,
        schema=schema,
        specification=specification,
        resolver=resolver,
        checkers=_checkers_of(validator.format_checker),
    ).seal()
