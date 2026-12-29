"""
SehatHub - Database Connection Pool Configuration
Manages a thread-safe MySQL connection pool with automatic reconnect
and optional SSL/TLS support for Cloud Managed MySQL (TiDB Cloud, Aiven, AWS RDS).
"""

import os
import threading
import mysql.connector
from mysql.connector import Error, pooling
from dotenv import load_dotenv

load_dotenv()

_pool_lock = threading.Lock()
_connection_pool = None


def _build_db_config():
    """Builds MySQL connection configuration from environment variables."""
    config = {
        'host': os.getenv('DB_HOST', 'localhost'),
        'port': int(os.getenv('DB_PORT', '3306')),
        'user': os.getenv('DB_USER', 'root'),
        'password': os.getenv('DB_PASSWORD', ''),
        'database': os.getenv('DB_NAME', 'sehathub_db'),
        'charset': 'utf8mb4',
        'use_unicode': True,
        'autocommit': False,
        'connection_timeout': 10,
    }

    ssl_ca = os.getenv('DB_SSL_CA', '').strip()
    ssl_mode = os.getenv('DB_SSL_MODE', '').strip().upper()
    if ssl_ca:
        config['ssl_ca'] = ssl_ca
        config['ssl_verify_cert'] = True
    elif ssl_mode in ('REQUIRED', 'VERIFY_CA', 'VERIFY_IDENTITY'):
        config['ssl_disabled'] = False

    return config


def _get_pool():
    """Initializes and returns the singleton MySQLConnectionPool."""
    global _connection_pool
    if _connection_pool is not None:
        return _connection_pool

    with _pool_lock:
        if _connection_pool is None:
            pool_size = int(os.getenv('DB_POOL_SIZE', '10'))
            config = _build_db_config()
            _connection_pool = pooling.MySQLConnectionPool(
                pool_name='sehathub_pool',
                pool_size=max(1, min(pool_size, 32)),
                pool_reset_session=True,
                **config,
            )
    return _connection_pool


def get_db_connection():
    """
    Borrows a healthy connection from the MySQL pool.
    Pings stale connections to prevent 'MySQL server has gone away' errors.
    Callers must invoke connection.close() in a finally block to return it to the pool.
    """
    try:
        pool = _get_pool()
        connection = pool.get_connection()
        if not connection.is_connected():
            connection.reconnect(attempts=2, delay=0.5)
        else:
            connection.ping(reconnect=True, attempts=2, delay=0.5)
        return connection
    except Error as e:
        print(f"Database connection error: {e}")
        return None
