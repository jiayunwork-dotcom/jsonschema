"""
Support for producing public (redacted) error reports.

The reports produced here intentionally carry only the location of each
validation error, the keyword which failed and any nested errors. Neither
messages, instances, schemas nor causes are ever included, so that they can
safely be forwarded to external support tooling.
"""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urljoin
import re

from attrs import evolve
import referencing
import referencing.exceptions
import referencing.jsonschema

from jsonschema import exceptions

_MARKER = "x-private"
_UNAVAILABLE = "public diagnostics unavailable"


def _outermost_private(path, private):
    """
    Return the shortest private prefix of ``path``, if one exists.
    """
    for length in range(len(path) + 1):
        candidate = path[:length]
        if candidate in private:
            return candidate
    return None


def _public(error, private):
    path = tuple(error.absolute_path)
    root = _outermost_private(path, private)
    if root is not None:
        return {"path": list(root), "keyword": None, "context": []}

    keyword = error.validator
    if not isinstance(keyword, str):
        keyword = None
    return {
        "path": list(path),
        "keyword": keyword,
        "context": [_public(each, private) for each in error.context],
    }


class _RetrievalCache:
    """
    A registry which retrieves any given URI at most once per validation.
    """

    def __init__(self, registry):
        self._retrieve = registry._retrieve
        self._cache = {}
        self.registry = evolve(registry, retrieve=self._cached)

    def _cached(self, uri):
        try:
            return self._cache[uri]
        except KeyError:
            pass
        resource = self._retrieve(uri)
        self._cache[uri] = resource
        return resource


class _Resolved:
    def __init__(self, contents, resolver):
        self.contents = contents
        self.resolver = resolver


class _LegacyResolver:
    """
    Resolve references against a deprecated `_RefResolver`, tracking scopes.

    Unlike the ``referencing`` based resolver, the legacy one carries a
    mutable scope stack, which is shared by every (sub*)schema. Each
    ``_LegacyResolver`` instead pins the scope that its schema lives at, so
    that walking subresources cannot be confused by the ambient state.
    """

    def __init__(self, resolver, scope):
        self._resolver = resolver
        self._scope = scope

    def in_subresource(self, schema):
        id = schema.get("$id") if isinstance(schema, Mapping) else None
        if isinstance(id, str):
            return _LegacyResolver(
                self._resolver,
                urljoin(self._scope, id),
            )
        return self

    def lookup(self, ref):
        resolver = self._resolver
        resolver.push_scope(self._scope)
        try:
            scope, contents = resolver.resolve(ref)
        finally:
            resolver.pop_scope()
        return _Resolved(
            contents=contents,
            resolver=_LegacyResolver(resolver, scope),
        )


class _Marker:
    """
    Find the instance locations hidden by ``x-private`` schemas.
    """

    def __init__(self, root_schema, specification, resolver):
        self._root_schema = root_schema
        self._specification = specification
        self._resolver = resolver
        self._private = set()
        self._seen = set()

    def marked(self, instance):
        """The ``x-private`` marked instance locations of ``instance``."""
        self._walk(self._root_schema, instance, (), self._resolver)
        return self._private

    def _walk(self, schema, instance, path, resolver):
        if schema is True or schema is False:
            return
        if not isinstance(schema, Mapping):
            return

        if schema.get(_MARKER) is True:
            self._private.add(path)
            return

        # The same schema location applied at the same instance location
        # again (within the same scope) is a reference cycle, not new
        # information.
        key = (id(schema), path, self._scope(resolver))
        if key in self._seen:
            return
        self._seen.add(key)

        if isinstance(instance, Mapping):
            self._walk_properties(schema, instance, path, resolver)

        if isinstance(instance, list):
            self._walk_items(schema, instance, path, resolver)

        for keyword in ("allOf", "anyOf", "oneOf"):
            subschemas = schema.get(keyword)
            if not isinstance(subschemas, (list, tuple)):
                continue
            for subschema in subschemas:
                self._walk(
                    subschema,
                    instance,
                    path,
                    self._subresource(resolver, subschema),
                )

        ref = schema.get("$ref")
        if isinstance(ref, str):
            resolved = resolver.lookup(ref)
            self._walk(resolved.contents, instance, path, resolved.resolver)

    def _walk_properties(self, schema, instance, path, resolver):
        properties = schema.get("properties")
        if isinstance(properties, Mapping):
            for name, subschema in properties.items():
                if name in instance:
                    self._walk(
                        subschema,
                        instance[name],
                        (*path, name),
                        self._subresource(resolver, subschema),
                    )

        patterns = schema.get("patternProperties")
        if isinstance(patterns, Mapping):
            for pattern, subschema in patterns.items():
                for name in instance:
                    if re.search(pattern, name):
                        self._walk(
                            subschema,
                            instance[name],
                            (*path, name),
                            self._subresource(resolver, subschema),
                        )

    def _walk_items(self, schema, instance, path, resolver):
        prefix = schema.get("prefixItems")
        count = 0
        if isinstance(prefix, (list, tuple)):
            count = len(prefix)
            for index, subschema in enumerate(prefix):
                if index >= len(instance):
                    break
                self._walk(
                    subschema,
                    instance[index],
                    (*path, index),
                    self._subresource(resolver, subschema),
                )

        items = schema.get("items")
        if items is not None:
            for index in range(count, len(instance)):
                self._walk(
                    items,
                    instance[index],
                    (*path, index),
                    self._subresource(resolver, items),
                )

    def _subresource(self, resolver, schema):
        if not (
            schema is True or schema is False or isinstance(schema, Mapping)
        ):
            return resolver
        if isinstance(resolver, _LegacyResolver):
            return resolver.in_subresource(schema)
        return resolver.in_subresource(
            self._specification.create_resource(schema),
        )

    @staticmethod
    def _scope(resolver):
        if isinstance(resolver, _LegacyResolver):
            return resolver._scope
        return resolver._base_uri


def public_errors(validator, instance):
    """
    Return the public (redacted) validation errors for ``instance``.
    """
    specification = referencing.jsonschema.specification_with(
        dialect_id=(
            validator.ID_OF(validator.META_SCHEMA) or "urn:unknown-dialect"
        ),
        default=referencing.Specification.OPAQUE,
    )

    legacy = validator._ref_resolver
    if legacy is not None:
        validation = validator
        resolver = _LegacyResolver(legacy, legacy.resolution_scope)
        scopes = list(legacy._scopes_stack)
    else:
        original = validator._resolver
        cached = _RetrievalCache(original._registry)
        resolver = evolve(original, registry=cached.registry)
        validation = validator.__class__(
            schema=validator.schema,
            format_checker=validator.format_checker,
            registry=cached.registry,
            _resolver=resolver,
        )

    try:
        errors = list(validation.iter_errors(instance))
        private = _Marker(
            validator.schema,
            specification,
            resolver,
        ).marked(instance)
    except (
        referencing.exceptions.Unresolvable,
        exceptions._RefResolutionError,
    ):
        raise exceptions.PublicErrorsError(_UNAVAILABLE) from None
    finally:
        if legacy is not None:
            # Keep each call independent, even if a reference failed.
            legacy._scopes_stack[:] = scopes

    return [_public(error, private) for error in errors]
