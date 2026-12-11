#!/bin/bash
set -e

echo "=== [ENTRYPOINT DEBUG] Starting MLflow at $(date) ==="
echo "MLFLOW_TRACKING_USERNAME: ${MLFLOW_TRACKING_USERNAME}"
echo "MLFLOW_BACKEND_STORE_URI: ${MLFLOW_BACKEND_STORE_URI}"
echo "MLFLOW_DEFAULT_ARTIFACT_ROOT: ${MLFLOW_DEFAULT_ARTIFACT_ROOT}"
echo "MLFLOW_HOST: ${MLFLOW_HOST:-0.0.0.0}"
echo "MLFLOW_PORT: ${MLFLOW_PORT:-5000}"

# Create necessary directories if they don't exist
mkdir -p /mlflow/mlflow_data /mlflow/mlflow_artifacts

# Start the MLflow server
if [ "$#" -eq 0 ]; then
    # The server needs all of these. Stop here rather than start it without a login.
    for var in MLFLOW_TRACKING_USERNAME MLFLOW_TRACKING_PASSWORD MLFLOW_FLASK_SERVER_SECRET_KEY \
               MLFLOW_BACKEND_STORE_URI MLFLOW_DEFAULT_ARTIFACT_ROOT \
               MLFLOW_AUTH_CONFIG_PATH MLFLOW_AUTH_DATABASE_URI MLFLOW_AUTH_DEFAULT_PERMISSION \
               MLFLOW_ALLOWED_HOSTS MLFLOW_CORS_ALLOWED_ORIGINS; do
        if [ -z "${!var}" ]; then
            echo "[ERROR] $var is not set. The MLflow server needs it (see sidecar.env)." >&2
            exit 1
        fi
    done
    # Same rule MLflow applies to the admin password; checked here so the error is clear
    if [ "${#MLFLOW_TRACKING_PASSWORD}" -le 12 ]; then
        echo "[ERROR] MLFLOW_TRACKING_PASSWORD must be longer than 12 characters." >&2
        exit 1
    fi
    # The key signs the auth app's CSRF tokens. Refuse the value that used to be
    # committed in sidecar.env, and short keys.
    if [ "$MLFLOW_FLASK_SERVER_SECRET_KEY" = "byk-mlflow-secret" ] || [ "${#MLFLOW_FLASK_SERVER_SECRET_KEY}" -lt 32 ]; then
        echo "[ERROR] MLFLOW_FLASK_SERVER_SECRET_KEY must come from Vault and be at least 32 characters." >&2
        exit 1
    fi

    # Schema migration. A new MLflow version can need a newer tracking database
    # schema, and the server will not start on an old one. For a SQLite store,
    # copy the database once per MLflow version before migrating, so the
    # previous version can be restored. Other backends must be backed up and
    # migrated by hand: mlflow db upgrade <backend-store-uri>.
    if [[ "$MLFLOW_BACKEND_STORE_URI" == sqlite:///* ]]; then
        db_path="${MLFLOW_BACKEND_STORE_URI#sqlite:///}"
        if [ -f "$db_path" ]; then
            mlflow_version="$(mlflow --version | awk '{print $NF}')"
            backup_path="${db_path}.before-mlflow-${mlflow_version}"
            if [ ! -f "$backup_path" ]; then
                cp -p "$db_path" "$backup_path"
                echo "[DB] Backed up $db_path to $backup_path"
            fi
            echo "[DB] Migrating the tracking database schema"
            mlflow db upgrade "$MLFLOW_BACKEND_STORE_URI"
        fi
    fi

    # MLflow reads the admin account only when it creates the auth database. Once
    # that database exists, changing these values does not change the admin login.
    # The password is escaped because MLflow parses this file with configparser,
    # which treats % as interpolation.
    mkdir -p "$(dirname "$MLFLOW_AUTH_CONFIG_PATH")"
    (
        umask 077
        cat > "$MLFLOW_AUTH_CONFIG_PATH" <<EOF
[mlflow]
default_permission = ${MLFLOW_AUTH_DEFAULT_PERMISSION}
database_uri = ${MLFLOW_AUTH_DATABASE_URI}
admin_username = ${MLFLOW_TRACKING_USERNAME}
admin_password = ${MLFLOW_TRACKING_PASSWORD//%/%%}
authorization_function = mlflow.server.auth:authenticate_request_basic_auth
EOF
    )
    export MLFLOW_AUTH_CONFIG_PATH

    exec mlflow server \
        --app-name basic-auth \
        --host "${MLFLOW_HOST:-0.0.0.0}" \
        --port "${MLFLOW_PORT:-5000}" \
        --backend-store-uri "$MLFLOW_BACKEND_STORE_URI" \
        --default-artifact-root "$MLFLOW_DEFAULT_ARTIFACT_ROOT" \
        --allowed-hosts "$MLFLOW_ALLOWED_HOSTS" \
        --cors-allowed-origins "$MLFLOW_CORS_ALLOWED_ORIGINS" \
        --workers 1
else
    exec "$@"
fi
