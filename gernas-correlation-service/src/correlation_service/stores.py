"""Storage for the correlation rows: an in-memory store (local runs, tests) and Cosmos DB (Azure), same four methods.

rows(businessTransactionId=None, aiFlowId=None) -> [(row, etag)]   one transaction's rows (one partition, or all when keyed by correlation id)
create(row) -> bool                                                  False if a row with this id exists (nothing written)
replace(row, etag) -> new etag                                       raises Conflict if the row changed since it was read
ping() -> bool
Every row carries "_id": the correlation id for the stored row, "<correlationId>:<resumeStep>" for an added row.
"""
import threading

from .core import ROW_FIELDS


class Conflict(Exception):
    """The row changed since it was read (Cosmos DB 412): read again and decide again."""


class Unavailable(Exception):
    """The store cannot be reached, or keeps conflicting (answered as 503)."""


class MemoryStore:
    """Rows in a dictionary, guarded by a lock; etags are version numbers."""

    def __init__(self):
        """An empty store (no arguments). Every write increases a version number, which serves as the etag."""
        self._rows, self._lock, self._version = {}, threading.Lock(), 0

    def rows(self, businessTransactionId=None, aiFlowId=None):
        """The rows of one business transaction, or — when only aiFlowId is given — of one AI flow.

        Args: businessTransactionId, aiFlowId — one of them.
        Returns: [(row, etag)] — copies, so callers cannot change the store by accident.
        """
        with self._lock:
            return [(dict(r), e) for r, e in self._rows.values()
                    if (r["businessTransactionId"] == businessTransactionId if businessTransactionId
                        else r["aiFlowId"] == aiFlowId)]

    def handover_rows(self, correlationId):
        """All rows of one hand-over, found by its correlation id in any transaction.

        Returns: [(row, etag)] — copies.
        """
        with self._lock:
            return [(dict(r), e) for r, e in self._rows.values() if r["correlationId"] == correlationId]

    def create(self, row):
        """Add a row unless its _id exists.

        Args: row — with _id.
        Returns: True when added; False when a row with that _id already exists (nothing changes).
        """
        with self._lock:
            key = (row["businessTransactionId"], row["_id"])          # as Cosmos DB: an id is unique within its partition
            if key in self._rows:
                return False
            self._version += 1
            self._rows[key] = (dict(row), str(self._version))
            return True

    def replace(self, row, etag):
        """Replace a row only if it has not changed since it was read.

        Args: row — with _id; etag — the etag returned with the row when it was read.
        Returns: the new etag.
        Raises: Conflict — the row is gone or has changed (someone else wrote first).
        """
        with self._lock:
            key = (row["businessTransactionId"], row["_id"])
            current = self._rows.get(key)
            if current is None or current[1] != etag:
                raise Conflict(row["_id"])
            self._version += 1
            self._rows[key] = (dict(row), str(self._version))
            return str(self._version)

    def ping(self):
        """Always ready (the store is in memory). Returns True."""
        return True


# Partition-key properties the store accepts. Whatever the property is called, its VALUE is always the (pseudonymised)
# business transaction id, so every hand-over of one transaction sits in ONE logical partition and is read with a
# single-partition query. correlation_id is the property FAB's provisioned container may use; it is a different property
# from correlationId (the hand-over id), which can never be the partition key: writing the transaction id there would
# overwrite the hand-over id.
PARTITION_FIELDS = ("businessTransactionId", "business_transaction_id", "correlation_id")


class CosmosStore:
    """Cosmos DB for NoSQL: document id = the row's _id, ttl on every document.

    The partition key is read from the container itself, so the store works with the decided /businessTransactionId
    and with a container FAB has already provisioned on /correlation_id. Either way the key's property holds the
    business transaction id, written into every document: one transaction = one logical partition = one single-partition
    query. (Without the property Cosmos DB would put every row in the "missing key" partition, and a query for one
    transaction's partition would find nothing.)
    Signs in with the Function App's managed identity unless a key is given (keys are for the emulator only).
    """

    def __init__(self, endpoint, database, container, ttl_days, key=None):
        """Connect to one Cosmos DB container.

        Args: endpoint — the account URI; database, container — names; ttl_days — how long each document lives;
              key — only for the local Cosmos DB emulator; without it the Function App's managed identity signs in
              (data-plane role Cosmos DB Built-in Data Contributor).
        """
        from azure.cosmos import exceptions                       # imported here: the local service needs no Azure package
        from azure.core import MatchConditions
        self._x, self._match = exceptions, MatchConditions.IfNotModified
        self._conn, self._container = (endpoint, database, container, key), None
        self._ttl = int(ttl_days) * 86400
        self._pk_field = None                                         # read from the container on first use

    @property
    def _c(self):
        """The Cosmos DB container client, created on first use.

        Creating it lazily keeps the app loading when Cosmos DB or the identity is unavailable at start-up: /readyz then
        answers 503 and the API answers store_unavailable, instead of the whole app failing to load.
        Raises: Unavailable — the client could not be created (endpoint, credential or network).
        """
        if self._container is None:
            try:
                from azure.cosmos import CosmosClient
                endpoint, database, container, key = self._conn
                credential = key
                if not key:
                    from azure.identity import DefaultAzureCredential
                    credential = DefaultAzureCredential()
                self._container = CosmosClient(endpoint, credential=credential).get_database_client(database).get_container_client(container)
            except Exception as e:
                raise Unavailable(f"connect: {type(e).__name__}") from e
        return self._container

    @_c.setter
    def _c(self, container):
        """Set the container client directly (tests and local stand-ins)."""
        self._container = container

    def _partition_field(self):
        """The container's partition-key property (e.g. businessTransactionId, correlation_id), read once."""
        if self._pk_field is None:
            try:
                props = self._c.read() or {}
            except self._x.CosmosHttpResponseError as e:
                raise Unavailable(f"container: {e.status_code}") from e
            except Unavailable:
                raise
            except Exception as e:
                raise Unavailable(f"container: {type(e).__name__}") from e
            paths = (props.get("partitionKey") or {}).get("paths") or ["/businessTransactionId"]
            field = paths[0].lstrip("/")
            if len(paths) != 1 or field not in PARTITION_FIELDS:
                why = (" — that is the hand-over id's property: recreate the container on /businessTransactionId or /correlation_id"
                       if field == "correlationId" else "")
                raise ValueError(f"unsupported partition key {paths}{why}: use /businessTransactionId (decided) or /correlation_id")
            self._pk_field = field
        return self._pk_field

    @property
    def partition_key(self):
        """The container's partition key path, e.g. /businessTransactionId or /correlation_id.

        Raises: ValueError — an unsupported path; Unavailable — the container cannot be read.
        """
        return "/" + self._partition_field()

    def _doc(self, row):
        """A row as a Cosmos DB document: the row's fields, id = _id, ttl, and the partition key's property holding the business transaction id."""
        doc = {f: row.get(f) for f in ROW_FIELDS}
        doc.update(id=row["_id"], ttl=self._ttl)
        pk = self._partition_field()
        doc[pk] = row["businessTransactionId"]                       # the key's property holds the transaction, always
        return doc

    def _row(self, doc):
        """A Cosmos DB document back as (row, etag)."""
        row = {f: doc.get(f) for f in ROW_FIELDS}
        row["_id"] = doc["id"]
        return row, doc["_etag"]

    def rows(self, businessTransactionId=None, aiFlowId=None):
        """The rows of one business transaction (a single-partition query), or of one AI flow (cross-partition, rare).

        Args: businessTransactionId, aiFlowId — one of them.
        Returns: [(row, etag)].
        Raises: Unavailable — Cosmos DB answered with an error; ValueError — unsupported partition key.
        """
        try:
            if businessTransactionId:                                   # one partition, whatever the key is called
                self._partition_field()
                docs = self._c.query_items("SELECT * FROM c WHERE c.businessTransactionId = @b",
                                           parameters=[{"name": "@b", "value": businessTransactionId}],
                                           partition_key=businessTransactionId)
            else:                                                    # rare: no transaction id, look up by AI flow id
                docs = self._c.query_items("SELECT * FROM c WHERE c.aiFlowId = @f",
                                           parameters=[{"name": "@f", "value": aiFlowId}],
                                           enable_cross_partition_query=True)
            return [self._row(d) for d in docs]
        except self._x.CosmosHttpResponseError as e:
            raise Unavailable(f"rows: {e.status_code}") from e

    def handover_rows(self, correlationId):
        """All rows of one hand-over, found by its correlation id in any partition (a cross-partition query: rare, indexed).

        Returns: [(row, etag)]. Raises: Unavailable — Cosmos DB answered with an error.
        """
        try:
            docs = self._c.query_items("SELECT * FROM c WHERE c.correlationId = @c", parameters=[{"name": "@c", "value": correlationId}],
                                       enable_cross_partition_query=True)
            return [self._row(d) for d in docs]
        except self._x.CosmosHttpResponseError as e:
            raise Unavailable(f"handover_rows: {e.status_code}") from e

    def create(self, row):
        """Create the document unless its id exists in the transaction's partition.

        Args: row — with _id.
        Returns: True when created; False when Cosmos DB answers 409 (it exists).
        Raises: Unavailable — any other Cosmos DB error.
        """
        try:
            self._c.create_item(self._doc(row))
            return True
        except self._x.CosmosResourceExistsError:
            return False
        except self._x.CosmosHttpResponseError as e:
            raise Unavailable(f"create: {e.status_code}") from e

    def replace(self, row, etag):
        """Replace the document only if its etag is unchanged (If-Match).

        Args: row — with _id; etag — from rows().
        Returns: the new etag.
        Raises: Conflict — Cosmos DB answers 412 or 404 (changed or gone); Unavailable — any other error.
        """
        try:
            return self._c.replace_item(item=row["_id"], body=self._doc(row), etag=etag, match_condition=self._match)["_etag"]
        except self._x.CosmosAccessConditionFailedError as e:
            raise Conflict(row["_id"]) from e
        except self._x.CosmosHttpResponseError as e:
            raise Unavailable(f"replace: {e.status_code}") from e

    def ping(self):
        """Ready only if the container answers AND its partition key is supported. Returns True or False (for /readyz)."""
        try:
            self._c.read()
            self._partition_field()                                  # an unsupported partition key is "not ready"
            return True
        except Exception:                                            # any failure means not ready
            return False
