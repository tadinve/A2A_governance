"""The small slice of Firestore this project uses, behind one interface.

Design rule: no durable state inside Cloud Run or Agent Runtime; it goes to
Firestore, which bills per operation and storage with no idle compute. Two
implementations of the same interface:

* ``FirestoreDocStore`` -- the real thing (google-cloud-firestore, imported
  lazily so local tests never need it);
* ``MemoryDocStore`` -- an in-process stand-in with the same semantics, for
  tests and local development.

Only what the stores need: get / create (fails if the document exists) / set /
update / delete, equality queries, and read-then-write transactions. Equality
queries on one field use Firestore's automatic single-field indexes, so no
composite index has to be created at deploy time; callers sort and filter the
(small) result in Python.
"""
from __future__ import annotations

import copy
import os
import threading
from typing import Any, Callable


class AlreadyExists(Exception):
    """create() found a document with that id: someone else got there first."""


def safe_id(value: str) -> str:
    """Firestore document ids may not contain '/' (or be '.'/'..')."""
    cleaned = value.replace("/", "%2F")
    return cleaned if cleaned not in {".", ".."} else f"id{cleaned}"


class MemoryDocStore:
    """Same contract as Firestore, in memory. Every call is serialised by one
    lock, so transactions are trivially isolated -- the property the real
    store gets from Firestore's optimistic transactions."""

    def __init__(self) -> None:
        self._data: dict[str, dict[str, dict[str, Any]]] = {}
        self._lock = threading.RLock()

    def get(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        with self._lock:
            found = self._data.get(collection, {}).get(doc_id)
            return copy.deepcopy(found) if found is not None else None

    def create(self, collection: str, doc_id: str, data: dict[str, Any]) -> None:
        with self._lock:
            docs = self._data.setdefault(collection, {})
            if doc_id in docs:
                raise AlreadyExists(f"{collection}/{doc_id}")
            docs[doc_id] = copy.deepcopy(data)

    def set(self, collection: str, doc_id: str, data: dict[str, Any]) -> None:
        with self._lock:
            self._data.setdefault(collection, {})[doc_id] = copy.deepcopy(data)

    def update(self, collection: str, doc_id: str, fields: dict[str, Any]) -> None:
        with self._lock:
            docs = self._data.get(collection, {})
            if doc_id not in docs:
                raise KeyError(f"{collection}/{doc_id} does not exist")
            docs[doc_id].update(copy.deepcopy(fields))

    def delete(self, collection: str, doc_id: str) -> None:
        with self._lock:
            self._data.get(collection, {}).pop(doc_id, None)

    def where(self, collection: str, field: str, value: Any) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            return [(i, copy.deepcopy(d)) for i, d in self._data.get(collection, {}).items()
                    if d.get(field) == value]

    def transaction(self, fn: Callable[[Any], Any]) -> Any:
        with self._lock:
            return fn(self)


class FirestoreDocStore:
    """google-cloud-firestore behind the same interface."""

    def __init__(self, client: Any = None, project: str | None = None, database: str | None = None):
        if client is None:
            from google.cloud import firestore
            client = firestore.Client(project=project or os.getenv("GOOGLE_CLOUD_PROJECT") or None,
                                      database=database or os.getenv("FIRESTORE_DATABASE", "(default)"))
        self.client = client

    def _ref(self, collection: str, doc_id: str):
        return self.client.collection(collection).document(doc_id)

    def get(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        snap = self._ref(collection, doc_id).get()
        return snap.to_dict() if snap.exists else None

    def create(self, collection: str, doc_id: str, data: dict[str, Any]) -> None:
        from google.api_core.exceptions import AlreadyExists as FirestoreAlreadyExists
        try:
            self._ref(collection, doc_id).create(data)
        except FirestoreAlreadyExists as exc:
            raise AlreadyExists(f"{collection}/{doc_id}") from exc

    def set(self, collection: str, doc_id: str, data: dict[str, Any]) -> None:
        self._ref(collection, doc_id).set(data)

    def update(self, collection: str, doc_id: str, fields: dict[str, Any]) -> None:
        self._ref(collection, doc_id).update(fields)

    def delete(self, collection: str, doc_id: str) -> None:
        self._ref(collection, doc_id).delete()

    def where(self, collection: str, field: str, value: Any) -> list[tuple[str, dict[str, Any]]]:
        from google.cloud.firestore_v1.base_query import FieldFilter
        query = self.client.collection(collection).where(filter=FieldFilter(field, "==", value))
        return [(snap.id, snap.to_dict()) for snap in query.stream()]

    def transaction(self, fn: Callable[[Any], Any]) -> Any:
        """Run fn(tx) in a Firestore transaction. Reads come first, then
        writes; Firestore retries fn on contention, so fn must only read and
        write through tx and raise to abort."""
        from google.cloud import firestore

        @firestore.transactional
        def run(transaction):
            return fn(_FirestoreTx(self, transaction))

        return run(self.client.transaction())


class _FirestoreTx:
    def __init__(self, store: FirestoreDocStore, transaction: Any):
        self._store, self._tx = store, transaction

    def get(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        snap = self._store._ref(collection, doc_id).get(transaction=self._tx)
        return snap.to_dict() if snap.exists else None

    def create(self, collection: str, doc_id: str, data: dict[str, Any]) -> None:
        self._tx.create(self._store._ref(collection, doc_id), data)

    def set(self, collection: str, doc_id: str, data: dict[str, Any]) -> None:
        self._tx.set(self._store._ref(collection, doc_id), data)

    def update(self, collection: str, doc_id: str, fields: dict[str, Any]) -> None:
        self._tx.update(self._store._ref(collection, doc_id), fields)


_shared: Any = None
_shared_lock = threading.Lock()


def shared() -> Any:
    """The process-wide document store: Firestore in the cloud, overridable in tests."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = FirestoreDocStore()
        return _shared


def use(store: Any) -> None:
    """Install a store (tests: MemoryDocStore()); None resets to the default."""
    global _shared
    with _shared_lock:
        _shared = store
