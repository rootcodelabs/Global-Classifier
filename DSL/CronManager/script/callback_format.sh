#!/bin/bash
source /app/scripts/load_constants.sh

echo "Started Shell Script for Dataset Generation Callback Processing"

# Check if environment variables are set
if [ -z "$filePath" ] || [ -z "$results" ] || [ -z "$taskId" ]; then
  echo "Please set the filePath, results, and taskId environment variables."
  exit 1
fi

# Logging function
log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1"
}
PROGRESS_UPDATE_URL="${GLOBAL_CLASSIFIER_RUUTER_PRIVATE}/internal/datasets/progress/update"

# CronManager runs jobs with an environment limited to the job's declared
# allowedEnvs (see CronService.executeJob) - PATH is never included, so
# bare `python3`/`pip` calls would resolve via bash's bare-bones fallback
# PATH and miss the venv entirely. Activating by absolute path fixes PATH
# for the rest of this script regardless of what CronManager passed in.
UV_BIN="/usr/local/bin/uv"
if [ ! -f "$UV_BIN" ]; then
    UV_BIN="/root/.local/bin/uv"
fi
if [ ! -f "$UV_BIN" ]; then
    echo "[UV] Installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh || {
        echo "Failed to install uv"
        exit 1
    }
    UV_BIN="/root/.local/bin/uv"
fi

VENV_PATH="/app/python_virtual_env"
source "$VENV_PATH/bin/activate" || {
    echo "Failed to activate virtual environment"
    exit 1
}

# Debug: Check Python environment
log "Python version: $(python3 --version)"
log "Python path: $(which python3)"

# Install required packages
log "Installing required Python packages..."
"$UV_BIN" pip install --python "$VENV_PATH/bin/python3" --quiet requests pydantic pandas || {
    log "Failed to install packages"
    exit 1
}
log "Required packages installed"

log "Dataset generation callback processing started"
log "File path: $filePath"
log "Encoded results length: ${#results} characters"

dataset_id=$(echo "$filePath" | grep -o '/[^/]*\.csv$' | sed 's|/\([^/]*\)\.csv$|\1|' || echo "unknown")
log "Extracted dataset ID: $dataset_id"

# Direct Python script path for processing generation callback (inside container)
CALLBACK_SCRIPT="/app/src/s3_dataset_processor/dataset_generation_callback_processor.py"

log "Calling direct Python script to process generation callback..."

# Create temporary file for response
temp_response="/tmp/callback_response.json"

# Update progress session with initial status
progress_update_payload=$(cat <<EOF
{
  "sessionId": "$taskId",
  "generationStatus": "New Dataset Uploading to s3",
  "generationMessage": "Preparing to Upload New Dataset to S3",
  "progressPercentage": 85,
  "processComplete": false
}
EOF
)

progress_update_response=$(curl -s -H "x-ruuter-service-key: ${CRONMANAGER_SERVICE_KEY:-}" -X POST "$PROGRESS_UPDATE_URL" \
  -H "Content-Type: application/json" \
  -d "$progress_update_payload")
echo "Progress session update response: $progress_update_response"

python3 "$CALLBACK_SCRIPT" \
  --file-path "$filePath" \
  --encoded-results "$results" \
  --output-json "$temp_response" \
  --session-id "$taskId" \
  > /tmp/callback_stdout.log 2> /tmp/callback_stderr.log
exit_code=$?

log "Python STDOUT:"
cat /tmp/callback_stdout.log

log "Python STDERR:"
cat /tmp/callback_stderr.log

log "Python script exit code: $exit_code"

if [ -f "$temp_response" ]; then
    log "Contents of output JSON:"
    cat "$temp_response"
else
    log "No output JSON file was generated."
fi

# Check if script execution was successful
if [ "$exit_code" -eq 0 ] && [ -f "$temp_response" ]; then
    log "Python script execution successful"
    
    response_body=$(cat "$temp_response")
    log "Response: $response_body"
    
    # Parse the response to get status information
    if command -v jq >/dev/null 2>&1; then
        status=$(echo "$response_body" | jq -r '.status // "unknown"')
        message=$(echo "$response_body" | jq -r '.message // "unknown"')
        
        log "Callback Processing Status:"
        log "  - Status: $status"
        log "  - Message: $message"
        log "  - Dataset ID: $dataset_id"
        
    else
        # Fallback parsing without jq
        log "jq not available, using grep/sed for parsing"
        
        status=$(echo "$response_body" | grep -o '"status":"[^"]*"' | sed 's/.*"status":"\([^"]*\)".*/\1/' || echo "unknown")
        message=$(echo "$response_body" | grep -o '"message":"[^"]*"' | sed 's/.*"message":"\([^"]*\)".*/\1/' || echo "unknown")
        
        log "Callback Processing Status:"
        log "  - Status: $status"
        log "  - Message: $message"
        log "  - Dataset ID: $dataset_id"
    fi
    
    # Check if callback processing was completed
    if [ "$status" = "completed" ]; then
        log "Dataset generation callback processed successfully"
        log "Callback payload has been sent to status update endpoint"
        log "   - agencies: [{agencyId: X, syncStatus: Synced_with_CKB/Sync_with_CKB_Failed}, ...]"
        log "   - datasetId: $dataset_id"
        log "   - generationStatus: Generation_Success/Generation_Failed"
        
    else
        log "Unexpected status received: $status"
        log "Message: $message"
    fi
    
    # Cleanup temp file
    rm -f "$temp_response"
    
else
    log "Python script execution failed with exit code: $exit_code"
    if [ -f "$temp_response" ]; then
        log "Error response: $(cat $temp_response)"
        rm -f "$temp_response"
    fi

    # Without this the run stays in progress until the 3-hour stuck clean-up
    if [[ "$dataset_id" =~ ^[0-9]+$ ]]; then
        failure_payload="{\"agencies\": [], \"datasetId\": $dataset_id, \"generationStatus\": \"Generation_Failed\"}"
        failure_response=$(curl -s -H "x-ruuter-service-key: ${CRONMANAGER_SERVICE_KEY:-}" -X POST "${GLOBAL_CLASSIFIER_RUUTER_PRIVATE}/internal/agencies/data/generation" \
          -H "Content-Type: application/json" \
          -d "$failure_payload")
        log "Failure status update response: $failure_response"
    else
        log "Could not read the dataset ID from the file path, so the failure was not reported"
    fi

    progress_update_payload=$(cat <<EOF
{
  "sessionId": "$taskId",
  "generationStatus": "Fail",
  "generationMessage": "Generation Failed",
  "progressPercentage": 100,
  "processComplete": true
}
EOF
)
    progress_update_response=$(curl -s -H "x-ruuter-service-key: ${CRONMANAGER_SERVICE_KEY:-}" -X POST "$PROGRESS_UPDATE_URL" \
      -H "Content-Type: application/json" \
      -d "$progress_update_payload")
    log "Progress status updated to failed: $progress_update_response"

    # Leftover files make the next run for the same agency fail to unpack
    find /app/data -mindepth 1 -maxdepth 1 ! -name processed -exec rm -rf {} +
    log "Removed this run's files from /app/data"
    exit 1
fi

log "Dataset generation callback processing completed successfully"
log "Summary: Dataset ID: $dataset_id, Request Status: $status"

exit 0