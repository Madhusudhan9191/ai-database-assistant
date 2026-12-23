from fastapi import APIRouter, HTTPException, Depends

from app.models.connection import ConnectionRequest
from app.db.connection_store import active_connection
from app.services.auth_service import get_current_user

router = APIRouter()


@router.post("/test-connection")
def test_connection(data: ConnectionRequest, current_user: dict = Depends(get_current_user)):

    try:
        # Load password from database if not provided (for secure auto-reconnect or database switching)
        password = data.password
        if not password and data.db_type != "sqlite":
            from app.db.metadata_db import get_user_connection
            saved = get_user_connection(current_user["id"])
            if (saved and 
                saved["db_type"] == data.db_type and 
                saved["host"] == data.host and 
                str(saved["port"]) == str(data.port) and 
                saved["username"] == data.username and
                saved.get("password")):
                password = saved["password"]
            else:
                raise HTTPException(
                    status_code=400,
                    detail="Database password is required. Please enter your database password."
                )

        if data.db_type == "postgres":
            import psycopg2

            conn = psycopg2.connect(
                dbname=data.database,
                user=data.username,
                password=password,
                host=data.host,
                port=data.port,
            )
            conn.close()

        elif data.db_type == "mysql":
            import pymysql

            conn = pymysql.connect(
                host=data.host,
                port=int(data.port),
                database=data.database,
                user=data.username,
                password=password,
            )
            conn.close()

        elif data.db_type == "oracle":
            import oracledb

            dsn = f"{data.host}:{data.port}/{data.database}"
            conn = oracledb.connect(
                user=data.username,
                password=password,
                dsn=dsn,
            )
            conn.close()

        elif data.db_type == "sqlite":
            import os, sqlite3
            if not os.path.exists(data.database):
                raise HTTPException(
                    status_code=400,
                    detail=f"SQLite database file not found at path: {data.database}"
                )
            conn = sqlite3.connect(data.database)
            conn.close()

        else:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported database type: {data.db_type}",
            )

        host_val = data.host or ("localhost" if data.db_type == "sqlite" else "")
        username_val = data.username or ("sqlite" if data.db_type == "sqlite" else "")

        # Save to metadata DB
        from app.db.metadata_db import save_user_connection
        save_user_connection(
            user_id=current_user["id"],
            db_type=data.db_type,
            host=host_val,
            port=str(data.port),
            database=data.database,
            username=username_val,
            password=password
        )

        # Save to active connection store
        active_connection["db_type"] = data.db_type
        active_connection["host"] = host_val
        active_connection["port"] = data.port
        active_connection["database"] = data.database
        active_connection["username"] = username_val
        active_connection["password"] = password

        return {
            "message": "Connection successful"
        }

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=400,
            detail=str(e),
        )


@router.post("/disconnect")
def disconnect(current_user: dict = Depends(get_current_user)):
    """Clears the active connection parameters and removes credentials from the metadata db."""
    try:
        from app.db.metadata_db import delete_user_connection
        delete_user_connection(current_user["id"])
        active_connection.clear()
        active_connection.update({
            "db_type": None,
            "host": None,
            "port": None,
            "database": None,
            "username": None,
            "password": None,
        })
        return {
            "message": "Disconnected and connection parameters cleared successfully."
        }
    except Exception as e:
        raise HTTPException(
            status_code=400,
            detail=str(e)
        )