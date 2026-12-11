#!/usr/bin/env python3
"""
Standalone script for processing dataset generation callbacks.
Uploads only the aggregated CSV, merging with previous if needed.
"""

import sys
import json
import argparse
import logging
import re
import requests
import traceback
import os
import shutil
import pandas as pd
from constants import (
    DATASET_UPDATE_URL,
    STATUS_UPDATE_URL,
    AGGREGATED_CSV_FILE,
    OUTPUT_DATA_DIR,
    SYNCED_WITH_CKB,
    SYNC_WITH_CKB_FAILED,
    SCRIPT_DIR,
    PROGRESS_UPDATE_URL,
    DATA_DIRECTORY,
    AGENCIES_IN_NETWORK_URL,
    LATEST_SUCCESSFUL_DATASET_URL,
)

# --- Logging Setup ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

# --- Python Path Setup ---
sys.path.insert(0, str(SCRIPT_DIR))

try:
    from services.url_decoder_service import URLDecoderService
    from services.s3_ferry_service import S3Ferry

    url_decoder_service = URLDecoderService()
    s3_ferry_service = S3Ferry()
except ImportError as e:
    logger.error(f"Failed to import services: {e}")
    traceback.print_exc()
    sys.exit(1)


def update_item_ids(df: pd.DataFrame, dataset_id: int) -> pd.DataFrame:
    """Update item_id column to format {dataset_id}_{row_number} (1-based)."""
    if "item_id" in df.columns:
        df = df.copy()
        df["item_id"] = [f"{dataset_id}_{i + 1}" for i in range(len(df))]
    return df


def update_dataset_version_id(df: pd.DataFrame, dataset_id: int) -> pd.DataFrame:
    """Update dataset_version_id column to the current dataset_id."""
    if "dataset_version_id" in df.columns:
        df = df.copy()
        df["dataset_version_id"] = dataset_id
    return df


def get_agencies_in_network() -> set:
    """Return the agency_ids that are still part of the network."""
    response = requests.post(
        AGENCIES_IN_NETWORK_URL,
        json={},
        headers={"Content-Type": "application/json"},
        timeout=30,
    )
    if response.status_code not in [200, 201]:
        raise RuntimeError(f"Failed to get agencies in network: {response.text}")
    agencies = {str(row["agencyId"]) for row in response.json()["response"]}
    logger.info(f"Agencies in network: {len(agencies)}")
    return agencies


def get_previous_successful_dataset_id(dataset_id: int) -> int | None:
    """Return the latest successfully generated version before this one, or None."""
    response = requests.post(
        LATEST_SUCCESSFUL_DATASET_URL,
        json={"datasetId": dataset_id},
        headers={"Content-Type": "application/json"},
        timeout=30,
    )
    if response.status_code not in [200, 201]:
        raise RuntimeError(f"Failed to get previous dataset version: {response.text}")
    rows = response.json()["response"]
    return int(rows[0]["id"]) if rows else None


def keep_agencies_in_network(df: pd.DataFrame, in_network: set) -> pd.DataFrame:
    """Drop the rows of agencies that are no longer part of the network."""
    filtered_df = df[df["agency_id"].astype(str).isin(in_network)]
    removed = len(df) - len(filtered_df)
    if removed:
        logger.info(f"Removed {removed} rows of agencies outside the network")
    return filtered_df


def combine_csvs_and_update_ids(
    prev_csv_path: str,
    curr_csv_path: str,
    dataset_id: int,
    output_path: str,
    in_network: set,
) -> str:
    """Combine previous and current CSVs, update item_id and dataset_version_id, and save to output_path."""
    try:
        prev_df = pd.read_csv(prev_csv_path, dtype={"agency_id": str})
        curr_df = pd.read_csv(curr_csv_path, dtype={"agency_id": str})
        # Agencies with new data in this run replace their old rows
        prev_df = prev_df[~prev_df["agency_id"].isin(curr_df["agency_id"].unique())]
        combined_df = pd.concat([prev_df, curr_df], ignore_index=True)
        combined_df = keep_agencies_in_network(combined_df, in_network)
        combined_df = update_item_ids(combined_df, dataset_id)
        combined_df = update_dataset_version_id(combined_df, dataset_id)
        combined_df.to_csv(output_path, index=False)
        logger.info(f"Combined CSV saved to {output_path}")
        return output_path
    except Exception as e:
        logger.error(f"Error combining CSVs: {e}")
        raise


def upload_csv_to_s3(local_csv_path: str, dataset_id: int) -> None:
    """Upload the CSV file to S3 using S3Ferry."""
    destination_file_path = f"/datasets/{dataset_id}/{AGGREGATED_CSV_FILE}"
    source_file_path = local_csv_path.replace("/app/", "")
    logger.info(f"Uploading {local_csv_path} to S3 as {destination_file_path}")
    response = s3_ferry_service.transfer_file(
        destination_file_path=destination_file_path,
        destination_storage_type="S3",
        source_file_path=source_file_path,
        source_storage_type="FS",
    )
    logger.info(f"S3 upload status: {response.status_code}")
    logger.info(f"S3 upload response: {response.text}")
    if response.status_code not in [200, 201]:
        raise RuntimeError(f"Failed to upload CSV to S3: {response.text}")


def notify_progress_uploading_to_s3(session_id: int) -> None:
    """Notify progress update: New Dataset Uploading to S3."""
    payload = {
        "sessionId": session_id,
        "generationStatus": "Success",
        "generationMessage": "Dataset has been uploaded to S3 and Dataset Generation is completed.",
        "progressPercentage": 100,
        "processComplete": True,
    }
    try:
        logger.info(
            f"Calling progress update endpoint: {PROGRESS_UPDATE_URL} with payload={payload}"
        )
        response = requests.post(
            PROGRESS_UPDATE_URL,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=30,
        )
        logger.info(f"Progress update response - HTTP Status: {response.status_code}")
        logger.info(f"Progress update response body: {response.text}")
        if response.status_code not in [200, 201]:
            logger.warning(f"Progress update endpoint returned error: {response.text}")
    except Exception as e:
        logger.error(f"Error calling progress update endpoint: {e}")
        traceback.print_exc()


def notify_dataset_update(output_csv_path: str) -> None:
    """Notify local dataset update endpoint before uploading to S3."""
    update_payload = {"filePath": output_csv_path}
    try:
        logger.info(
            f"Calling dataset update endpoint: {DATASET_UPDATE_URL} with filePath={output_csv_path}"
        )
        update_response = requests.post(
            DATASET_UPDATE_URL,
            json=update_payload,
            headers={"Content-Type": "application/json"},
            timeout=30,
        )
        logger.info(
            f"Dataset update response - HTTP Status: {update_response.status_code}"
        )
        logger.info(f"Dataset update response body: {update_response.text}")
        if update_response.status_code not in [200, 201]:
            logger.warning(
                f"Dataset update endpoint returned error: {update_response.text}"
            )
    except Exception as e:
        logger.error(f"Error calling dataset update endpoint: {e}")
        traceback.print_exc()


def send_status_update(dataset_id: int, encoded_results: str) -> None:
    """Send status update to Ruuter."""
    decoded_results = url_decoder_service.decode_signed_urls(encoded_results)
    agencies = []
    overall_success = True
    for result in decoded_results:
        dataset_metadata = result.get("dataset_metadata", {})
        agency_id = dataset_metadata.get("agency_id", "unknown")
        success = result.get("success", False)
        sync_status = SYNCED_WITH_CKB if success else SYNC_WITH_CKB_FAILED
        agencies.append({"agencyId": agency_id, "syncStatus": sync_status})
        if not success:
            overall_success = False

    generation_status = "Generation_Success" if overall_success else "Generation_Failed"
    callback_payload = {
        "agencies": agencies,
        "datasetId": dataset_id,
        "generationStatus": generation_status,
    }

    logger.info(f"Sending callback payload to: {STATUS_UPDATE_URL}")
    try:
        response = requests.post(
            STATUS_UPDATE_URL,
            json=callback_payload,
            headers={"Content-Type": "application/json"},
            timeout=30,
        )
        logger.info(f"Status update response - HTTP Status: {response.status_code}")
        logger.info(f"Status update response body: {response.text}")
    except Exception as e:
        logger.error(f"Error sending callback to status update endpoint: {e}")
        traceback.print_exc()


def cleanup_temporary_files() -> None:
    """Clean up all temporary files and directories after successful S3 upload."""
    cleanup_summary = []

    try:
        # Clean up /app/data directory (downloaded and extracted source datasets)
        data_dir = DATA_DIRECTORY
        if os.path.exists(data_dir):
            _cleanup_directory_contents(data_dir, cleanup_summary)

        # Clean up ENTIRE /app/output_datasets directory (all generated files)
        output_dir = OUTPUT_DATA_DIR
        if os.path.exists(output_dir):
            _cleanup_directory_contents(output_dir, cleanup_summary)

        # Log cleanup results
        _log_cleanup_results(cleanup_summary)

    except Exception as e:
        logger.error(f"Error during cleanup: {e}")


def _cleanup_directory_contents(directory: str, cleanup_summary: list) -> None:
    """Clean up all contents of a directory while preserving the directory itself."""
    for item in os.listdir(directory):
        item_path = os.path.join(directory, item)
        try:
            if os.path.isfile(item_path):
                os.remove(item_path)
                cleanup_summary.append(f"Removed file: {item_path}")
            elif os.path.isdir(item_path):
                shutil.rmtree(item_path)
                cleanup_summary.append(f"Removed directory: {item_path}")
        except Exception as e:
            logger.warning(f"Failed to remove {item_path}: {e}")


def _log_cleanup_results(cleanup_summary: list) -> None:
    """Log the results of the cleanup operation."""
    if cleanup_summary:
        logger.info("Cleanup completed successfully:")
        for item in cleanup_summary:
            logger.info(f"  - {item}")
    else:
        logger.info("No temporary files found to clean up")


def process_callback_background(
    file_path: str, encoded_results: str, session_id: int
) -> None:
    """Process the dataset generation callback: upload CSV to S3 and send status update."""
    try:
        logger.info(f"Starting processing for: {file_path}")

        # Extract dataset ID from file path (e.g., output_datasets/12.csv -> 12)
        dataset_id_match = re.search(r"/([^/]+)\.csv$", file_path)
        dataset_id = int(dataset_id_match.group(1)) if dataset_id_match else None
        if not dataset_id:
            logger.error("Could not extract dataset_id from file path.")
            return

        logger.info(f"Extracted dataset ID: {dataset_id}")

        current_csv_path = file_path
        output_csv_path = f"{OUTPUT_DATA_DIR}/{dataset_id}_aggregated.csv"

        # Fail the run if the list can't be fetched, so no version keeps agencies that left
        in_network = get_agencies_in_network()
        # Merge with the latest successful version, not dataset_id - 1, which may have failed
        prev_dataset_id = get_previous_successful_dataset_id(dataset_id)

        if prev_dataset_id is None:
            logger.info("No previous dataset. Using current CSV only.")
            df = pd.read_csv(current_csv_path)
            df = keep_agencies_in_network(df, in_network)
            df = update_item_ids(df, dataset_id)
            df = update_dataset_version_id(df, dataset_id)
            df.to_csv(output_csv_path, index=False)
        else:
            logger.info(f"Merging with previous successful version {prev_dataset_id}")
            prev_csv_local = f"{OUTPUT_DATA_DIR}/{prev_dataset_id}_prev.csv"
            prev_csv_s3_path = f"datasets/{prev_dataset_id}/{AGGREGATED_CSV_FILE}"
            logger.info(
                f"Attempting to download previous CSV from S3: {prev_csv_s3_path}"
            )
            try:
                response = s3_ferry_service.transfer_file(
                    destination_file_path=prev_csv_local.replace("/app/", ""),
                    destination_storage_type="FS",
                    source_file_path=prev_csv_s3_path,
                    source_storage_type="S3",
                )
                logger.info(f"S3 download status: {response.status_code}")
                if response.status_code in [200, 201] and os.path.exists(
                    prev_csv_local
                ):
                    logger.info(f"Previous CSV downloaded to {prev_csv_local}")
                    combine_csvs_and_update_ids(
                        prev_csv_local,
                        current_csv_path,
                        dataset_id,
                        output_csv_path,
                        in_network,
                    )
                else:
                    logger.warning("Previous CSV not found in S3, using current only.")
                    df = pd.read_csv(current_csv_path)
                    df = keep_agencies_in_network(df, in_network)
                    df = update_item_ids(df, dataset_id)
                    df = update_dataset_version_id(df, dataset_id)
                    df.to_csv(output_csv_path, index=False)
            except Exception as e:
                logger.warning(
                    f"Failed to download previous CSV: {e}. Using current only."
                )
                df = pd.read_csv(current_csv_path)
                df = keep_agencies_in_network(df, in_network)
                df = update_item_ids(df, dataset_id)
                df = update_dataset_version_id(df, dataset_id)
                df.to_csv(output_csv_path, index=False)

        notify_dataset_update(output_csv_path)
        upload_csv_to_s3(output_csv_path, dataset_id)
        send_status_update(dataset_id, encoded_results)

        logger.info("Processing completed successfully")

        # Clean up temporary files before final notification
        cleanup_temporary_files()

        notify_progress_uploading_to_s3(session_id)

    except Exception as e:
        logger.error(f"Error in processing: {str(e)}")
        traceback.print_exc()
        raise


def parse_args():
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="Process dataset generation callback")
    parser.add_argument(
        "--file-path", required=True, help="File path of the generated dataset CSV"
    )
    parser.add_argument(
        "--encoded-results", required=True, help="Encoded results string"
    )
    parser.add_argument("--output-json", help="Output JSON file path for response")
    parser.add_argument(
        "--session-id", required=True, help="Session ID for the callback"
    )
    return parser.parse_args()


def main():
    """Main function to handle callback processing."""
    args = parse_args()
    try:
        logger.info("Starting callback processing...")
        logger.info(f"File path: {args.file_path}")
        logger.info(f"Encoded results length: {len(args.encoded_results)} characters")

        process_callback_background(
            args.file_path, args.encoded_results, args.session_id
        )

        response = {
            "message": "Callback processing completed successfully",
            "status": "completed",
            "file_path": args.file_path,
        }

        if args.output_json:
            with open(args.output_json, "w") as f:
                json.dump(response, f, indent=2)
            logger.info(f"Response written to: {args.output_json}")

        print(json.dumps(response))
        logger.info("Callback processing completed successfully")

    except Exception as e:
        logger.error(f"Error processing callback: {str(e)}")
        traceback.print_exc()
        error_response = {
            "message": f"Callback processing failed: {str(e)}",
            "status": "error",
            "file_path": args.file_path,
        }
        if args.output_json:
            with open(args.output_json, "w") as f:
                json.dump(error_response, f, indent=2)
        print(json.dumps(error_response))
        sys.exit(1)


if __name__ == "__main__":
    main()
