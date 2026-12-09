"""Database connection management for ClickHouse Client."""

import re
import threading
import traceback
from contextlib import contextmanager

import clickhouse_connect

from config import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_QUERY_RETRIES,
    DEFAULT_SEND_RECEIVE_TIMEOUT,
    cipher_suite,
)

CLICKHOUSE_CA_CERT = "certifi"


class DatabaseManager:
    """Manage a sessionless client shared by Explorer and metadata requests."""

    def __init__(self):
        self.client: clickhouse_connect.Client | None = None
        self.is_connected = False
        self.connection_info = {}
        self._lock = threading.Lock()
        self._connect_attempt: object | None = None
        self._client_users: dict[clickhouse_connect.Client, int] = {}

    def connect(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        database: str,
        connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
        send_receive_timeout: int = DEFAULT_SEND_RECEIVE_TIMEOUT,
        query_retries: int = DEFAULT_QUERY_RETRIES,
    ) -> tuple[bool, str]:
        """
        Connect to ClickHouse database.

        Args:
            host: Database host
            port: Database port
            username: Database username
            password: Database password
            database: Database name
            connect_timeout: HTTP connection timeout in seconds
            send_receive_timeout: Send/receive timeout in seconds
            query_retries: Maximum number of retries for requests

        Returns:
            tuple: (success: bool, message: str)
        """
        if not all([host, str(port), username, database]):
            return False, "All fields except password must be filled"
        try:
            port = int(port)
        except ValueError:
            return False, f"Port must be a number, got: {port}"

        attempt = object()
        with self._lock:
            self._connect_attempt = attempt

        candidate = None
        connection_info = {}
        try:
            candidate = clickhouse_connect.get_client(
                host=host,
                port=port,
                username=username,
                password=password,
                database=database,
                secure=True,
                ca_cert=CLICKHOUSE_CA_CERT,
                autogenerate_session_id=False,
                connect_timeout=connect_timeout,
                send_receive_timeout=send_receive_timeout,
                query_retries=query_retries,
            )
            candidate.query("SELECT 1")
            connection_info = {
                "host": host,
                "port": port,
                "username": username,
                "database": database,
            }
            message = f"Connected successfully to {host}:{port}"
        except Exception as e:
            self._close_client(candidate)
            candidate = None
            message = (
                f"Connection failed:\nError type: {type(e).__name__}\n"
                f"Error message: {e}\nDetails:\n{traceback.format_exc()}"
            )

        with self._lock:
            current_attempt = self._connect_attempt is attempt
            retired = (
                self._replace_client(candidate, connection_info)
                if current_attempt
                else candidate
            )

        self._close_client(retired)
        if not current_attempt:
            return False, "Connection attempt was superseded"
        return candidate is not None, message

    def test_credentials(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        database: str,
        connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
        send_receive_timeout: int = DEFAULT_SEND_RECEIVE_TIMEOUT,
        query_retries: int = DEFAULT_QUERY_RETRIES,
    ) -> tuple[bool, str]:
        """
        Test connection credentials without storing the connection.

        Args:
            host: Database host
            port: Database port
            username: Database username
            password: Database password
            database: Database name
            connect_timeout: HTTP connection timeout in seconds
            send_receive_timeout: Send/receive timeout in seconds
            query_retries: Maximum number of retries for requests

        Returns:
            tuple: (success: bool, message: str)
        """
        test_client = None
        try:
            # Validate inputs
            if not all([host, str(port), username, database]):
                return False, "All fields except password must be filled"

            # Validate port
            try:
                port = int(port)
            except ValueError:
                return False, f"Port must be a number, got: {port}"

            # Create temporary client for testing
            test_client = clickhouse_connect.get_client(
                host=host,
                port=port,
                username=username,
                password=password,
                database=database,
                secure=True,
                ca_cert=CLICKHOUSE_CA_CERT,
                connect_timeout=connect_timeout,
                send_receive_timeout=send_receive_timeout,
                query_retries=query_retries,
            )

            # Test connection
            test_client.query("SELECT 1")

            return True, f"Credentials are valid for {host}:{port}"

        except Exception as e:
            error_msg = "Credential test failed:\n"
            error_msg += f"Error type: {type(e).__name__}\n"
            error_msg += f"Error message: {str(e)}\n"
            error_msg += f"Details:\n{traceback.format_exc()}"
            return False, error_msg
        finally:
            self._close_client(test_client)

    def disconnect(self) -> str:
        """Detach immediately and close the client once its last query exits."""
        with self._lock:
            self._connect_attempt = None
            was_connected = self.client is not None
            retired = self._replace_client(None, {})

        self._close_client(retired)
        if was_connected:
            return "Disconnected from database"
        return "Not connected to database"

    def _replace_client(self, client, connection_info):
        """Replace the active client under the lock and return any idle old client."""
        previous = self.client
        self.client = client
        self.is_connected = client is not None
        self.connection_info = connection_info
        if previous is not client and previous not in self._client_users:
            return previous
        return None

    @contextmanager
    def _use_client(self, expected_client=None):
        with self._lock:
            client = self.client
            if expected_client is not None and client is not expected_client:
                raise RuntimeError("The connection changed. Run the request again.")
            if client is not None:
                self._client_users[client] = self._client_users.get(client, 0) + 1

        try:
            yield client
        finally:
            if client is not None:
                with self._lock:
                    users = self._client_users[client] - 1
                    if users:
                        self._client_users[client] = users
                    else:
                        del self._client_users[client]
                    retired = users == 0 and self.client is not client
                if retired:
                    self._close_client(client)

    @staticmethod
    def _close_client(client) -> None:
        """Close a ClickHouse client without masking the caller's result."""
        if client is None:
            return
        try:
            client.close()
        except Exception:
            pass

    def execute_query(self, query: str, *, expected_client=None):
        """Fetch all rows before releasing the connection used by this request."""
        with self._use_client(expected_client) as client:
            if client is None:
                raise RuntimeError("Not connected to database")
            result = client.query(query)
            # ClickHouse Connect may defer reading remaining blocks until this access.
            _ = result.result_rows
            return result

    def get_tables(self, *, expected_client=None) -> list[str]:
        """Get the table list for the connection that requested it."""
        with self._use_client(expected_client) as client:
            if client is not None:
                try:
                    result = client.query("SHOW TABLES")
                    return [str(row[0]) for row in result.result_rows]
                except Exception:
                    pass
        return []

    def get_table_columns(self, table_name: str) -> list[tuple[str, str]]:
        """Get column names and types for a table."""
        with self._use_client() as client:
            if client is not None:
                try:
                    query = f"DESCRIBE TABLE `{table_name.strip()}`"
                    result = client.query(query)
                    return [(str(row[0]), str(row[1])) for row in result.result_rows]
                except Exception:
                    pass
        return []


class ConnectionPool:
    """Per-tab connection pool — one clickhouse_connect.Client per tab, created lazily.

    The lock only guards the _clients dict; actual I/O (get_client, query) happens
    outside the lock so each tab's connection is fully independent.
    """

    def __init__(self):
        self._credentials: dict | None = None
        self._clients: dict[int, object] = {}
        self._tab_tokens: dict[int, object] = {}
        self._lock = threading.Lock()

    def configure(self, credentials: dict | None) -> None:
        """Store credentials and close clients tied to a different connection."""
        credentials = dict(credentials) if credentials is not None else None
        with self._lock:
            if credentials == self._credentials:
                return
            clients = list(self._clients.values())
            self._clients.clear()
            self._tab_tokens.clear()
            self._credentials = credentials

        for client in clients:
            DatabaseManager._close_client(client)

    @property
    def is_configured(self) -> bool:
        return self._credentials is not None

    def prepare_query(self, tab_id: int) -> object:
        """Bind a queued query to the tab and connection active at submission."""
        with self._lock:
            if not self._credentials:
                raise RuntimeError("Connection pool is not configured")
            return self._tab_tokens.setdefault(tab_id, object())

    def is_current(self, tab_id: int, token: object) -> bool:
        with self._lock:
            return self._tab_tokens.get(tab_id) is token

    def get_or_create_client(self, tab_id: int, *, token: object | None = None):
        """Return the cached client for tab_id, creating one if needed."""
        if token is None:
            token = self.prepare_query(tab_id)
        with self._lock:
            if self._tab_tokens.get(tab_id) is not token:
                raise RuntimeError("The connection changed. Run the query again.")
            if tab_id in self._clients:
                return self._clients[tab_id]
            creds = dict(self._credentials)  # snapshot before releasing lock

        client = clickhouse_connect.get_client(
            host=creds["host"],
            port=int(creds["port"]),
            username=creds["username"],
            password=creds.get("password", ""),
            database=creds["database"],
            secure=True,
            ca_cert=CLICKHOUSE_CA_CERT,
            connect_timeout=creds.get("connect_timeout", DEFAULT_CONNECT_TIMEOUT),
            send_receive_timeout=creds.get(
                "send_receive_timeout", DEFAULT_SEND_RECEIVE_TIMEOUT
            ),
            query_retries=creds.get("query_retries", DEFAULT_QUERY_RETRIES),
        )

        with self._lock:
            is_current = self._tab_tokens.get(tab_id) is token
            if is_current:
                existing_client = self._clients.setdefault(tab_id, client)
                if existing_client is client:
                    return client

        DatabaseManager._close_client(client)
        if not is_current:
            raise RuntimeError("The connection changed. Run the query again.")
        return existing_client

    def execute_query(
        self,
        tab_id: int,
        query: str,
        *,
        token: object | None = None,
        streaming: bool = False,
    ):
        """Execute a query, refreshing once if its connection reports unknown table."""
        if token is None:
            token = self.prepare_query(tab_id)
        client = self.get_or_create_client(tab_id, token=token)
        try:
            result = client.query(query)
        except Exception as error:
            if not self._is_unknown_table_error(error):
                raise

            # Query tabs keep independent HTTP clients.  After a table rename, a
            # long-lived client can remain attached to a server that has not yet
            # observed the new table name, even though the explorer's connection
            # already has.  Recreate this tab's client and retry exactly once.
            with self._lock:
                stale_client = None
                if self._clients.get(tab_id) is client:
                    stale_client = self._clients.pop(tab_id)
            DatabaseManager._close_client(stale_client)
            refreshed_client = self.get_or_create_client(tab_id, token=token)
            result = refreshed_client.query(query)

        if not streaming:
            _ = result.result_rows
        return result

    def release(self, tab_id: int) -> None:
        """Close and remove the client for a closed or stale tab."""
        with self._lock:
            self._tab_tokens.pop(tab_id, None)
            client = self._clients.pop(tab_id, None)

        DatabaseManager._close_client(client)

    def close_all(self) -> None:
        """Close every per-tab client."""
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
            self._tab_tokens.clear()

        for client in clients:
            DatabaseManager._close_client(client)

    @staticmethod
    def _is_unknown_table_error(error: Exception) -> bool:
        """Return whether ClickHouse reported UNKNOWN_TABLE (error code 60)."""
        message = str(error).upper()
        return "UNKNOWN_TABLE" in message or bool(
            re.search(r"\bCODE\s*:?\s*60\b", message)
        )


def encrypt_password(password: str) -> str:
    """Encrypt password for storage."""
    if not password:
        return ""
    return cipher_suite.encrypt(password.encode()).decode()


def decrypt_password(encrypted: str) -> str:
    """Decrypt password from storage."""
    if not encrypted:
        return ""
    try:
        return cipher_suite.decrypt(encrypted.encode()).decode()
    except Exception:
        return ""
