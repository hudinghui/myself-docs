from __future__ import annotations

import json
import sys
from typing import Any

from .config import MySQLConfig, load_config
from .guards import prepare_readonly_query

try:
    import mysql.connector
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:  # pragma: no cover
    missing_dependency_error = exc
    mysql = None
    FastMCP = None
else:
    missing_dependency_error = None


# 查询单个 database 下所有表的列结构
SCHEMA_SQL = """
SELECT
  c.table_schema,
  c.table_name,
  c.column_name,
  c.data_type,
  c.is_nullable,
  c.column_key,
  c.column_default,
  c.column_comment
FROM information_schema.columns AS c
WHERE c.table_schema = %s
ORDER BY c.table_name, c.ordinal_position
""".strip()


# 查询所有非系统 database 下所有表的列结构
ALL_SCHEMA_SQL = """
SELECT
  c.table_schema,
  c.table_name,
  c.column_name,
  c.data_type,
  c.is_nullable,
  c.column_key,
  c.column_default,
  c.column_comment
FROM information_schema.columns AS c
WHERE c.table_schema NOT IN ('information_schema', 'mysql', 'performance_schema', 'sys')
ORDER BY c.table_schema, c.table_name, c.ordinal_position
""".strip()


def _get_connection(config: MySQLConfig, database: str | None = None):
    if missing_dependency_error is not None:  # pragma: no cover
        raise RuntimeError(
            "Missing dependencies. Install project dependencies before running the server."
        ) from missing_dependency_error

    connect_kwargs: dict[str, Any] = {
        "host": config.host,
        "port": config.port,
        "user": config.user,
        "password": config.password,
        "connection_timeout": config.connect_timeout,
    }
    # 优先使用显式传入的 database，其次使用配置里的默认 database；都没有则不指定库
    target = database or config.database
    if target:
        connect_kwargs["database"] = target
    return mysql.connector.connect(**connect_kwargs)


def create_server(config: MySQLConfig | None = None) -> Any:
    if FastMCP is None:  # pragma: no cover
        raise RuntimeError(
            "FastMCP is unavailable. Run `pip install -e .` inside mysql-mcp-server first."
        ) from missing_dependency_error

    # 网关复用时传入已加载配置；本地 STDIO 启动仍按原方式自动加载。
    config = config or load_config()
    mcp = FastMCP("mysql-readonly")

    @mcp.resource("schema://tables")
    def schema_tables() -> str:
        with _get_connection(config) as conn:
            with conn.cursor(dictionary=True) as cursor:
                if config.database:
                    cursor.execute(SCHEMA_SQL, (config.database,))
                else:
                    cursor.execute(ALL_SCHEMA_SQL)
                rows = cursor.fetchall()
        return json.dumps(rows, ensure_ascii=False, indent=2, default=str)

    @mcp.tool()
    def list_databases() -> dict[str, Any]:
        """列出 MySQL 服务器上所有的 database（数据库）名称。"""
        with _get_connection(config) as conn:
            with conn.cursor() as cursor:
                cursor.execute("SHOW DATABASES")
                rows = cursor.fetchall()
        databases = [row[0] for row in rows]
        return {"databases": databases, "count": len(databases)}

    @mcp.tool()
    def list_tables(database: str) -> dict[str, Any]:
        """列出指定 database 下的所有表名。

        Args:
            database: 要查询的数据库名。
        """
        with _get_connection(config) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = %s ORDER BY table_name",
                    (database,),
                )
                rows = cursor.fetchall()
        tables = [row[0] for row in rows]
        return {"database": database, "tables": tables, "count": len(tables)}

    @mcp.tool()
    def describe_database(database: str) -> dict[str, Any]:
        """返回指定 database 下所有表的列结构（schema 元数据）。

        Args:
            database: 要查询的数据库名。
        """
        with _get_connection(config) as conn:
            with conn.cursor(dictionary=True) as cursor:
                cursor.execute(SCHEMA_SQL, (database,))
                rows = cursor.fetchall()
        return {"database": database, "columns": rows, "row_count": len(rows)}

    @mcp.tool()
    def query_readonly(sql: str, database: str = "", limit: int = 200) -> dict[str, Any]:
        """执行只读 SQL 查询（仅允许 SELECT / WITH / EXPLAIN）。

        可通过 database 参数指定在哪个库下执行；留空则使用配置中的默认库。
        SQL 中也可以直接使用 `库名.表名` 进行跨库查询。

        Args:
            sql: 要执行的只读 SQL 语句。
            database: 可选，执行查询的目标数据库名，留空使用默认库。
            limit: 最多返回的行数。
        """
        safe_sql, safe_limit = prepare_readonly_query(sql, limit=limit, max_limit=config.max_limit)
        with _get_connection(config, database=database or None) as conn:
            with conn.cursor() as cursor:
                cursor.execute(safe_sql)
                columns = [column[0] for column in (cursor.description or [])]
                rows = cursor.fetchmany(size=safe_limit) if columns else []
        return {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "limit": safe_limit,
        }

    return mcp


def main() -> None:
    try:
        server = create_server()
        server.run()
    except Exception as exc:  # pragma: no cover
        print(f"mysql-mcp-server startup error: {exc}", file=sys.stderr)
        raise


if __name__ == "__main__":
    main()
